import json
import math
import os
import inspect
import warnings
from collections import deque
from typing import Any, Callable, Optional, Union
from decimal import Decimal, localcontext
from urllib.parse import urlparse

from . import PyBujia

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql.types import ArrayType, DataType, DecimalType, DoubleType, FloatType, MapType, StructType


DEFAULT_FLOAT_ABS_TOL: float = 1e-9

# Most row comparisons compare_dfs_data makes to pair rows that sort out of order,
# so a failing comparison of large DataFrames reports quickly instead of hanging.
MAX_ROW_MATCHING_COMPARISONS: int = 1_000_000


def _is_nan(value: Union[float, Decimal]) -> bool:
    return value.is_nan() if isinstance(value, Decimal) else math.isnan(value)


def _numbers_close(a: Union[float, Decimal], b: Union[float, Decimal], abs_tol: float) -> bool:
    """Checks whether two floats/decimals are equal within an absolute tolerance.

    Two NaNs are considered equal. When a Decimal is involved the difference is
    computed with Decimal arithmetic, so no precision is lost to a float conversion.
    """
    if _is_nan(a) or _is_nan(b):
        return _is_nan(a) and _is_nan(b)
    if a == b:
        return True
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        a_dec = a if isinstance(a, Decimal) else Decimal(str(a))
        b_dec = b if isinstance(b, Decimal) else Decimal(str(b))
        with localcontext() as ctx:
            ctx.prec = 100  # More than Spark's max decimal precision (38) on both sides of the subtraction
            return abs(a_dec - b_dec) <= Decimal(str(abs_tol))
    return math.isclose(a, b, rel_tol=0.0, abs_tol=abs_tol)


def compare_dicts(
    result_row: dict[str, Any], expected_row: dict[str, Any], float_abs_tol: float = DEFAULT_FLOAT_ABS_TOL
) -> None:
    """Compares two dictionaries field-by-field using absolute tolerance for floats.

    Args:
        result_row (dict): Actual result dictionary.
        expected_row (dict): Expected result dictionary.
        float_abs_tol (float): Absolute tolerance for float/decimal comparison.

    Raises:
        ValueError: If a key is missing in the expected row.
        AssertionError: If any value mismatches.
    """

    missing_keys = set(result_row) - set(expected_row)
    if missing_keys:
        raise ValueError(
            f"The following columns don't exist in the expected result row: {missing_keys} — {expected_row}"
        )

    extra_keys = set(expected_row) - set(result_row)
    if extra_keys:
        raise ValueError(f"The following columns are missing from the result row: {extra_keys} — {result_row}")

    for field, result_value in result_row.items():
        expected_value = expected_row[field]
        if isinstance(result_value, (float, Decimal)) and isinstance(expected_value, (float, Decimal)):
            assert _numbers_close(result_value, expected_value, float_abs_tol), (
                f"Field '{field}' mismatch: {result_value} != {expected_value} "
                f"(float_abs_tol={float_abs_tol}) — Row: {result_row} vs {expected_row}"
            )
        else:
            assert result_value == expected_value, (
                f"Field '{field}' mismatch: {result_value!r} != {expected_value!r} "
                f"({type(result_value)} vs {type(expected_value)}) — Row: {result_row} vs {expected_row}"
            )


def compare_dfs_data(
    result_df: DataFrame, expected_df: DataFrame, float_abs_tol: float = DEFAULT_FLOAT_ABS_TOL
) -> None:
    """Compares two Spark DataFrames for content equality.

    Row order is ignored: every result row must match its own expected row, with floats
    and decimals compared within `float_abs_tol`. Rows are first compared in sorted order.
    If that fails, rows are paired one-to-one within groups of rows whose non-fractional
    columns are equal. When that would need more than MAX_ROW_MATCHING_COMPARISONS row
    comparisons (large tables whose columns are mostly float, double or decimal), the pairing
    is skipped and the comparison fails, even if a pairing within the tolerance might exist.

    Args:
        result_df (DataFrame): Actual DataFrame.
        expected_df (DataFrame): Expected DataFrame.
        float_abs_tol (float): Absolute tolerance for float/decimal comparison.

    Raises:
        AssertionError: If row counts or contents differ.
    """
    result_rows = result_df.sort(*result_df.columns).collect()
    expected_rows = expected_df.sort(*expected_df.columns).collect()

    if len(result_rows) != len(expected_rows):
        raise AssertionError(f"Row count mismatch: actual={len(result_rows)} vs expected={len(expected_rows)}")

    result_dicts = [row.asDict() for row in result_rows]
    expected_dicts = [row.asDict() for row in expected_rows]

    # Fast path: after sorting, matching rows are usually at the same position
    first_mismatch: Optional[AssertionError] = None
    for result_record, expected_record in zip(result_dicts, expected_dicts):
        try:
            compare_dicts(result_record, expected_record, float_abs_tol)
        except AssertionError as ex:
            first_mismatch = ex
            break
    if first_mismatch is None:
        return

    # Floats that are equal within the tolerance can still sort in a different order, which
    # misaligns the rows. Look for a one-to-one pairing of result and expected rows instead.
    # Rows can only match if all their non-fractional columns are equal, so only rows in the
    # same group are compared.
    fractional_columns = _fractional_columns(result_df.schema) | _fractional_columns(expected_df.schema)
    exact_columns = sorted(set(result_df.columns) - fractional_columns)
    groups: dict[Any, tuple[list[int], list[int]]] = {}
    for i, record in enumerate(result_dicts):
        groups.setdefault(_exact_key(record, exact_columns), ([], []))[0].append(i)
    for j, record in enumerate(expected_dicts):
        groups.setdefault(_exact_key(record, exact_columns), ([], []))[1].append(j)

    num_comparisons = sum(len(result_ids) * len(expected_ids) for result_ids, expected_ids in groups.values())
    if num_comparisons > MAX_ROW_MATCHING_COMPARISONS:
        raise AssertionError(
            f"Rows differ at their sorted positions (float_abs_tol={float_abs_tol}). Matching rows one-to-one "
            f"was skipped: it needs {num_comparisons} row comparisons, the limit is {MAX_ROW_MATCHING_COMPARISONS}. "
            "The rows may still match within the tolerance in a different order; raise "
            "pybujia.helpers.MAX_ROW_MATCHING_COMPARISONS to check."
        ) from first_mismatch

    candidates: list[list[int]] = [[] for _ in result_dicts]
    for result_ids, expected_ids in groups.values():
        for i in result_ids:
            candidates[i] = [j for j in expected_ids if _rows_match(result_dicts[i], expected_dicts[j], float_abs_tol)]
    match_of_result = _max_bipartite_matching(candidates, len(expected_dicts))
    if all(j is not None for j in match_of_result):
        return

    matched_expected = {j for j in match_of_result if j is not None}
    unmatched_result = [row for row, j in zip(result_dicts, match_of_result) if j is None]
    unmatched_expected = [row for j, row in enumerate(expected_dicts) if j not in matched_expected]
    max_shown = 10
    raise AssertionError(
        f"{len(unmatched_result)} result rows have no matching expected row (float_abs_tol={float_abs_tol}).\n"
        f"Unmatched result rows: {unmatched_result[:max_shown]}\n"
        f"Unmatched expected rows: {unmatched_expected[:max_shown]}"
    ) from first_mismatch


def _fractional_columns(schema: StructType) -> set[str]:
    """Names of the top-level columns compared with a tolerance: float, double and decimal."""
    return {field.name for field in schema.fields if isinstance(field.dataType, (FloatType, DoubleType, DecimalType))}


def _hashable(value: Any) -> Any:
    """Converts a collected Spark value to a hashable one that's equal exactly when the values are equal."""
    if isinstance(value, dict):
        return frozenset((_hashable(key), _hashable(item)) for key, item in value.items())
    if isinstance(value, (list, tuple)):  # Includes Row, which compares as a tuple
        return tuple(_hashable(item) for item in value)
    if isinstance(value, bytearray):
        return bytes(value)
    return value


def _exact_key(record: dict[str, Any], exact_columns: list[str]) -> tuple:
    return tuple(_hashable(record[column]) for column in exact_columns)


def _rows_match(result_row: dict[str, Any], expected_row: dict[str, Any], float_abs_tol: float) -> bool:
    try:
        compare_dicts(result_row, expected_row, float_abs_tol)
    except AssertionError:
        return False
    return True


def _max_bipartite_matching(candidates: list[list[int]], num_right: int) -> list[Optional[int]]:
    """Finds a maximum one-to-one matching between left and right items.

    Uses augmenting paths (Kuhn's algorithm) found with a breadth-first search, so it
    doesn't recurse and works for any number of rows.

    Args:
        candidates (list[list[int]]): For each left item, the indexes of the right items it may match.
        num_right (int): Number of right items.

    Returns:
        list[Optional[int]]: For each left item, the index of its matched right item, or None.
    """
    match_of_left: list[Optional[int]] = [None] * len(candidates)
    match_of_right: list[Optional[int]] = [None] * num_right

    for start in range(len(candidates)):
        reached_from: dict[int, int] = {}  # right item -> left item it was reached from
        queue = deque([start])
        free_right: Optional[int] = None
        while queue and free_right is None:
            left = queue.popleft()
            for right in candidates[left]:
                if right in reached_from:
                    continue
                reached_from[right] = left
                matched_left = match_of_right[right]
                if matched_left is None:
                    free_right = right
                    break
                queue.append(matched_left)

        # Flip the matches along the path back to the start
        right_item = free_right
        while right_item is not None:
            left = reached_from[right_item]
            previous_right = match_of_left[left]
            match_of_left[left] = right_item
            match_of_right[right_item] = left
            right_item = None if left == start else previous_right

    return match_of_left


def compare_dfs_schemas(
    result_schema: StructType,
    expected_schema: StructType,
    check_nullability: bool = False,
) -> None:
    """Compares two Spark schemas for equality.

    Args:
        result_schema (StructType): Actual schema.
        expected_schema (StructType): Expected schema.
        check_nullability (bool): Whether to include nullability in comparison.

    Raises:
        AssertionError: If schemas differ.
    """

    result_columns = _type_signature(result_schema, check_nullability)[1]
    expected_columns = _type_signature(expected_schema, check_nullability)[1]

    if result_columns == expected_columns:
        return

    first_difference = ""
    for result_column, expected_column in zip(result_columns, expected_columns):
        if result_column != expected_column:
            first_difference = f"First difference: {result_column} vs expected {expected_column}\n"
            break
    raise AssertionError(
        f"Schemas mismatch found (check_nullability={check_nullability}):\n{first_difference}"
        f"Result:   {result_schema}\nExpected: {expected_schema}"
    )


def _type_signature(data_type: DataType, check_nullability: bool) -> Any:
    """Builds a comparable signature of a Spark type, recursing into structs, arrays and maps.

    Nested nullability (struct fields, array elements, map values) is included only when
    `check_nullability` is True. Leaf types are compared by their simple string, so for example
    decimal precision and scale count. Field metadata is ignored.
    """

    def nullability(flag: bool) -> Optional[bool]:
        return flag if check_nullability else None

    if isinstance(data_type, StructType):
        return (
            "struct",
            [
                (field.name, _type_signature(field.dataType, check_nullability), nullability(field.nullable))
                for field in data_type.fields
            ],
        )
    if isinstance(data_type, ArrayType):
        return ("array", _type_signature(data_type.elementType, check_nullability), nullability(data_type.containsNull))
    if isinstance(data_type, MapType):
        return (
            "map",
            _type_signature(data_type.keyType, check_nullability),
            _type_signature(data_type.valueType, check_nullability),
            nullability(data_type.valueContainsNull),
        )
    return data_type.simpleString()


def compare_dfs(
    result_df: DataFrame,
    expected_df: DataFrame,
    float_abs_tol: float = DEFAULT_FLOAT_ABS_TOL,
    check_nullability: bool = True,
) -> None:
    """Compares two Spark DataFrames for content and schemas equality.

    Args:
        result_df (DataFrame): Actual DataFrame.
        expected_df (DataFrame): Expected DataFrame.
        float_abs_tol (float): Absolute tolerance for float/decimal comparison.
        check_nullability (bool): Whether to include nullability in schemas comparison.

    Raises:
        AssertionError: If row counts, contents or schemas differ
    """
    compare_dfs_data(result_df, expected_df, float_abs_tol)
    compare_dfs_schemas(result_df.schema, expected_df.schema, check_nullability=check_nullability)


def get_spark_session(
    warehouse_dir: Optional[str] = None,
    extra_configs: Optional[dict[str, str]] = None,
) -> SparkSession:
    """Creates a local SparkSession configured for testing.

    If a session already exists it's reused, and settings that are fixed when Spark starts,
    like the warehouse directory and the Java options, keep their first values. A warning
    is raised when an explicitly requested warehouse directory differs from the one in use.

    Args:
        warehouse_dir (Optional[str]): Optional warehouse directory. When omitted, an existing
            session is reused as is, otherwise a "pyspark-data" directory next to the caller's
            file is used.
        extra_configs (Optional[dict[str, str]]): Additional Spark configs.

    Returns:
        SparkSession: Configured Spark session.
    """
    warehouse_dir_requested = warehouse_dir is not None or "spark.sql.warehouse.dir" in (extra_configs or {})
    if warehouse_dir is None:
        caller_file = inspect.stack()[1].filename
        warehouse_dir = os.path.join(os.path.dirname(caller_file), "pyspark-data")

    configs = {
        "spark.driver.extraJavaOptions": "-Duser.timezone=GMT",
        "spark.executor.extraJavaOptions": "-Duser.timezone=GMT",
        "spark.sql.session.timeZone": "UTC",
        "spark.sql.shuffle.partitions": 1,
        "spark.sql.warehouse.dir": warehouse_dir,
    }

    if extra_configs is not None:
        configs.update(extra_configs)

    existing_session = SparkSession.getActiveSession()
    if existing_session is not None:
        if warehouse_dir_requested:
            _warn_if_warehouse_ignored(existing_session, str(configs["spark.sql.warehouse.dir"]))
        # Some Spark versions (3.0) copy builder options into the existing session, so new
        # databases would go to the new directory while the rest stays in the old one.
        # Not passing it keeps the first session's directory for everything.
        del configs["spark.sql.warehouse.dir"]

    builder = SparkSession.builder.appName("unit-tests")  # type: ignore
    for key, value in configs.items():
        builder = builder.config(key, value)

    return builder.master("local[1]").getOrCreate()


def _local_path(path: str) -> str:
    """Normalizes a local path or file: URI, so equal directories compare equal."""
    if path.startswith("file:"):
        path = urlparse(path).path
    return os.path.normpath(os.path.abspath(path))


def _warn_if_warehouse_ignored(session: SparkSession, requested_dir: str) -> None:
    """Warns when an existing session uses a different warehouse directory than requested.

    The warehouse directory is read from the SparkContext configuration, which is fixed
    when Spark starts and reflects the directory actually in use.
    """
    current_dir = session.sparkContext.getConf().get("spark.sql.warehouse.dir")
    if current_dir is not None and _local_path(current_dir) == _local_path(requested_dir):
        return
    in_use = current_dir if current_dir is not None else "Spark's default"
    warnings.warn(
        f"A Spark session already exists, so warehouse_dir '{requested_dir}' is ignored and tables are "
        f"stored in {in_use}. Only the first session's warehouse dir and Java options apply.",
        UserWarning,
        stacklevel=3,
    )


def get_table_schema(db_name: str, table_name: str, base_path: str) -> StructType:
    """Loads a schema JSON file and converts it to StructType.

    Args:
        db_name (str): Database name.
        table_name (str): Table name.
        base_path (str): Root path to schemas.

    Returns:
        StructType: Parsed schema.
    """
    schema_path = os.path.join(base_path, db_name, f"{table_name}.json")
    with open(schema_path) as f:
        schema = json.load(f)

    for field in schema.get("fields", []):
        field.setdefault("metadata", {})
        field.setdefault("nullable", True)

    return StructType.fromJson(schema)


def spark_job_test(
    spark_session: SparkSession,
    input_tables: list[tuple[str, str]],
    output_tables: list[tuple[str, str]],
    run_spark_job: Callable,
    fixtures: PyBujia,
    no_assert: bool = False,
    expected_table_suffix: str = "__expected",
    float_abs_tol: float = DEFAULT_FLOAT_ABS_TOL,
    check_schemas: bool = True,
    check_schemas_nullability: bool = False,
) -> None:
    """Runs a Spark job with data populated from fixtures and validates output.

    Args:
        spark_session (SparkSession): Active Spark session.
        input_tables (list[tuple]): List of (db, table) for input.
        output_tables (list[tuple]): List of (db, table) for output.
        run_spark_job (Callable): Function that runs the Spark job.
        fixtures (PyBujia): Fixture loader instance.
        no_assert (bool): Whether to skip result assertions.
        expected_table_suffix (str): suffix for the expected tables names.
        float_abs_tol (float): Absolute tolerance for float/decimal comparison.
        check_schemas (bool): Flag to compare dataframes schemas or not.
        check_schemas_nullability (bool): Whether to check nullability in schemas comparison.

    Raises:
        AssertionError: If actual output does not match expected output.
    """

    all_required_tables = input_tables + [(db, table + expected_table_suffix) for db, table in output_tables]
    all_required_databases = {db for db, _ in all_required_tables}

    for db_name in all_required_databases:
        spark_session.sql(f"CREATE DATABASE IF NOT EXISTS {db_name}")

    for db_name, table_name in all_required_tables:
        fully_qualified_name = f"{db_name}.{table_name}"
        df = fixtures.get_dataframe(fully_qualified_name)
        df.write.mode("overwrite").saveAsTable(fully_qualified_name)

    # Drop output tables left over from earlier runs, so a job that doesn't write its
    # output fails instead of passing against stale data. Outputs that are also inputs
    # (jobs that read and overwrite the same table) were just populated above and are kept.
    # Spark resolves unquoted table names case-insensitively, so compare them the same way.
    input_names = {(db.lower(), table.lower()) for db, table in input_tables}
    for db_name, table_name in output_tables:
        if (db_name.lower(), table_name.lower()) not in input_names:
            spark_session.sql(f"DROP TABLE IF EXISTS {db_name}.{table_name}")

    run_spark_job()

    if no_assert:
        return

    for db_name, table_name in output_tables:
        output_table_name = f"{db_name}.{table_name}"
        expected_output_table_name = output_table_name + expected_table_suffix

        output_df = spark_session.table(output_table_name)
        expected_output_df = spark_session.table(expected_output_table_name)

        compare_dfs_data(output_df, expected_output_df, float_abs_tol)
        if check_schemas:
            compare_dfs_schemas(output_df.schema, expected_output_df.schema, check_schemas_nullability)


class Literal:
    """Wrapper for a literal value to distinguish it from fixture references.

    This is used in testing to explicitly mark input arguments or expected
    results as raw values, rather than fixture table identifiers.

    Attributes:
        _value (Any): The wrapped literal value.
    """

    def __init__(self, value: Any):
        """Initializes a Literal wrapper.

        Args:
            value (Any): The literal value to wrap.
        """
        self._value = value

    def unwrap(self) -> Any:
        """Returns the wrapped literal value.

        Returns:
            Any: The original, unwrapped value.
        """
        return self._value


def _resolve_arg(value: Union[Literal, str, Any], fixtures: PyBujia) -> Union[DataFrame, Any]:
    """Resolves an argument value, determining if it's a fixture or a literal.

    This utility function is used to normalize inputs or expected outputs
    in `spark_method_test`. It handles three cases:

    - If the value is a `Literal`, unwrap and return the contained value.
    - If the value is a string, treat it as a fixture table ID and return the corresponding DataFrame.
    - Otherwise, return the value as-is.

    Args:
        value (Union[Literal, str, Any]): The input to resolve. Can be a Literal-wrapped value,
            a fixture table name (str), or any raw value.
        fixtures (PyBujia): The fixture loader used to retrieve DataFrames for string references.

    Returns:
        Union[DataFrame, Any]: The resolved value, which may be a DataFrame or any other value.
    """
    if isinstance(value, Literal):
        return value.unwrap()
    if isinstance(value, str):
        return fixtures.get_dataframe(value)
    return value


def spark_method_test(
    method: Callable,
    fixtures: PyBujia,
    expected_result: Union[Union[str, Literal], list[Union[str, Literal]]],
    input_args: Optional[list[Union[str, Literal]]] = None,
    input_kwargs: Optional[dict[str, Union[str, Literal]]] = None,
    float_abs_tol: float = DEFAULT_FLOAT_ABS_TOL,
    check_schemas: bool = True,
    check_schemas_nullability: bool = False,
) -> None:
    """Tests any PySpark transformation method using fixture-based and literal inputs.

    Supports comparing outputs as PySpark DataFrames, numeric types with float tolerance,
    or raw values using equality.

    Args:
        method (Callable): The transformation method to test.
        fixtures (PyBujia): Fixture loader that can fetch DataFrames by table ID.
        expected_result (Union[Union[str, Literal], list[Union[str, Literal]]]): Expected output(s), either as:
            - Fixture table ID(s), or
            - Literal(...) wrapped values for direct input.
        input_args (Optional[list[Union[str, Literal]]]): List of positional arguments:
            - Fixture table IDs (str), or
            - Literal(...) wrapped values for direct input.
        input_kwargs (Optional[dict[str, Union[str, Literal]]]): List of keyword arguments:
            - Fixture table IDs (str), or
            - Literal(...) wrapped values for direct input.
        float_abs_tol (float, optional): Absolute tolerance for float/decimal comparisons.
            Defaults to DEFAULT_FLOAT_ABS_TOL.
        check_schemas (bool): Flag to compare dataframes schemas or not.
        check_schemas_nullability (bool): Whether to check nullability in schemas comparison.

    Raises:
        AssertionError: If actual and expected outputs do not match in value, structure,
            or within the specified float tolerance.
    """

    input_args = input_args or []
    input_kwargs = input_kwargs or {}

    if not isinstance(expected_result, (list, tuple)):
        expected_result = [expected_result]

    prepared_positional_args = [_resolve_arg(arg_value, fixtures) for arg_value in input_args]
    prepared_kwargs = {arg_name: _resolve_arg(arg_value, fixtures) for arg_name, arg_value in input_kwargs.items()}

    result = method(*prepared_positional_args, **prepared_kwargs)

    if not isinstance(result, (list, tuple)):
        result = [result]

    assert len(result) == len(expected_result), f"Expected {len(expected_result)} outputs, got {len(result)}"

    for res_val, res_exp_val in zip(result, expected_result):
        # Only the expected values reference fixtures, the method's results are compared as returned
        val = res_val
        val_exp = _resolve_arg(res_exp_val, fixtures)

        if isinstance(val_exp, DataFrame):
            assert isinstance(val, DataFrame), f"Expected a DataFrame, got {type(val).__name__}: {val!r}"
            result_df = val
            expected_df = val_exp
            compare_dfs_data(result_df, expected_df, float_abs_tol)
            if check_schemas:
                compare_dfs_schemas(result_df.schema, expected_df.schema, check_schemas_nullability)
        elif isinstance(val, (float, Decimal)) and isinstance(val_exp, (float, Decimal)):
            assert _numbers_close(val, val_exp, float_abs_tol), f"mismatch: {val} != {val_exp} "
        else:
            assert val == val_exp, f"mismatch: {val} != {val_exp}"
