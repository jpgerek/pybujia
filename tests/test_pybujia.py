import os
import warnings

import pytest


from decimal import Decimal
from pyspark.sql import SparkSession
from pyspark.sql.types import (
    ArrayType,
    BooleanType,
    IntegerType,
    LongType,
    MapType,
    StringType,
    StructField,
    StructType,
)

from pybujia import PyBujia, DataConversionError, DataParsingError, TableNotFoundError
from pybujia.helpers import (
    Literal,
    _max_bipartite_matching,
    _resolve_arg,
    compare_dicts,
    compare_dfs_data,
    compare_dfs_schemas,
    get_spark_session,
    get_table_schema,
    spark_job_test,
    spark_method_test,
)
import pybujia.helpers


class TestPyBujia:
    CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
    FILE_FIXTURES_PATH = os.path.join(CURRENT_DIR, "pyspark_job.tests.md")

    _spark: SparkSession
    _fixtures: PyBujia

    @classmethod
    def setup_class(cls) -> None:
        cls._spark = get_spark_session()  # Reuses the session from conftest.py
        cls._fixtures = PyBujia(cls.FILE_FIXTURES_PATH, cls._spark)

    def test_compare_dicts_exact_match(self):
        result = {"a": 1, "b": "foo", "c": 3.14}
        expected = {"a": 1, "b": "foo", "c": 3.14}
        compare_dicts(result, expected)

    def test_compare_dicts_float_within_tolerance(self):
        result = {"x": 1.00001}
        expected = {"x": 1.00002}
        compare_dicts(result, expected, float_abs_tol=1e-4)

    def test_compare_dicts_float_outside_tolerance(self):
        result = {"x": 1.0}
        expected = {"x": 1.1}
        with pytest.raises(AssertionError):
            compare_dicts(result, expected, float_abs_tol=1e-3)

    def test_compare_dicts_decimal_within_tolerance(self):
        result = {"y": Decimal("2.0001")}
        expected = {"y": Decimal("2.0002")}
        compare_dicts(result, expected, float_abs_tol=1e-3)

    def test_compare_dicts_missing_key_in_expected(self):
        result = {"a": 1, "b": 2}
        expected = {"a": 1}
        with pytest.raises(ValueError):
            compare_dicts(result, expected)

    def test_compare_dicts_extra_key_in_expected(self):
        result = {"a": 1}
        expected = {"a": 1, "b": 2}
        with pytest.raises(ValueError):
            compare_dicts(result, expected)

    def test_compare_dicts_non_float_mismatch(self):
        result = {"a": 1, "b": "foo"}
        expected = {"a": 1, "b": "bar"}
        with pytest.raises(AssertionError):
            compare_dicts(result, expected)

    @classmethod
    def schemas_fetcher(cls, table_name: str) -> StructType:
        db_name, table_name, *_ = table_name.split(".")
        return get_table_schema(db_name, table_name, base_path=os.path.join(cls.CURRENT_DIR, "schemas"))

    def test_compare_dfs_schemas_matching_without_nullability(self) -> None:
        schema1 = StructType(
            [
                StructField("name", StringType(), True),
                StructField("age", IntegerType(), False),
            ]
        )
        schema2 = StructType(
            [
                StructField("name", StringType(), False),  # nullability ignored
                StructField("age", IntegerType(), True),
            ]
        )
        compare_dfs_schemas(schema1, schema2, check_nullability=False)

    def test_compare_dfs_schemas_matching_with_nullability(self) -> None:
        schema1 = StructType(
            [
                StructField("name", StringType(), True),
                StructField("age", IntegerType(), False),
            ]
        )
        schema2 = StructType(
            [
                StructField("name", StringType(), True),
                StructField("age", IntegerType(), False),
            ]
        )
        compare_dfs_schemas(schema1, schema2, check_nullability=True)

    def test_compare_dfs_schemas_mismatched_column_name(self) -> None:
        schema1 = StructType(
            [
                StructField("name", StringType(), True),
            ]
        )
        schema2 = StructType(
            [
                StructField("full_name", StringType(), True),
            ]
        )
        with pytest.raises(AssertionError, match="Schemas mismatch found"):
            compare_dfs_schemas(schema1, schema2)

    def test_compare_dfs_schemas_mismatched_data_type(self) -> None:
        schema1 = StructType(
            [
                StructField("age", IntegerType(), True),
            ]
        )
        schema2 = StructType(
            [
                StructField("age", StringType(), True),
            ]
        )
        with pytest.raises(AssertionError, match="Schemas mismatch found"):
            compare_dfs_schemas(schema1, schema2)

    def test_compare_dfs_schemas_mismatched_nullability_with_check(self) -> None:
        schema1 = StructType(
            [
                StructField("age", IntegerType(), True),
            ]
        )
        schema2 = StructType(
            [
                StructField("age", IntegerType(), False),
            ]
        )
        with pytest.raises(AssertionError, match="Schemas mismatch found"):
            compare_dfs_schemas(schema1, schema2, check_nullability=True)

    def test_compare_dfs_schemas_ignore_nullability_difference(self) -> None:
        schema1 = StructType(
            [
                StructField("age", IntegerType(), True),
            ]
        )
        schema2 = StructType(
            [
                StructField("age", IntegerType(), False),
            ]
        )
        compare_dfs_schemas(schema1, schema2, check_nullability=False)

    def test_compare_dfs_schemas_column_order_matters(self) -> None:
        schema1 = StructType(
            [
                StructField("name", StringType(), True),
                StructField("age", IntegerType(), True),
            ]
        )
        schema2 = StructType(
            [
                StructField("age", IntegerType(), True),
                StructField("name", StringType(), True),
            ]
        )
        with pytest.raises(AssertionError):
            compare_dfs_schemas(schema1, schema2)

    @pytest.mark.parametrize(
        "input_value, expected_value",
        [
            (Literal(123), 123),
            (Literal("string"), "string"),
        ],
    )
    def test__resolve_args_literals(self, input_value, expected_value) -> None:
        result = _resolve_arg(input_value, self._fixtures)
        assert result == expected_value

    def test__resolve_args_table_ids(self) -> None:
        table_id = "my_db.table1"
        expected_value = self._fixtures.get_dataframe(table_id)
        compare_dfs_data(_resolve_arg(table_id, self._fixtures), expected_value)

    @pytest.mark.parametrize(
        "input_value, expected_value",
        [
            ([["---", "---"]], True),
            ([[" :---", "---:", ":---: "]], True),
            ([["--", "---"]], False),
            ([["---", "data"]], False),
            ([["---|", "---"]], False),
            ([["---"]], True),
            ([["   ---   "]], True),
            ([["---", "---", "---"]], True),
            ([["-- ", " :-- ", ":--:"]], False),
        ],
    )
    def test_is_markdown_table(self, input_value, expected_value) -> None:
        assert PyBujia._is_markdown_table(input_value) == expected_value

    @pytest.mark.parametrize(
        "header, expected_names, expected_types",
        [
            (["id`int`", "name`string`"], ["id", "name"], ["int", "string"]),
            (["col1`int`", "col2`float`", "col3`bool`"], ["col1", "col2", "col3"], ["int", "float", "bool"]),
            (["col1", "col2"], ["col1", "col2"], []),  # No types provided, valid case
            ([" age`int` ", "  name  `string`  "], ["age", "name"], ["int", "string"]),  # Whitespace handling
        ],
    )
    def test_extract_col_names_and_types_valid(self, header, expected_names, expected_types) -> None:
        names, types_ = PyBujia._extract_col_names_and_types(header)
        assert names == expected_names
        assert types_ == expected_types

    def test_extract_col_names_and_types_mismatched(self) -> None:
        header = ["id`int`", "name"]
        with pytest.raises(DataParsingError, match="missing the data types"):
            PyBujia._extract_col_names_and_types(header)

    @pytest.mark.parametrize(
        "input_str, expected_output",
        [
            ("my_table", "my_table"),
            (" my_table ", "my_table"),
            ("[users](#users)", "users"),
            ("[ table_1 ](#link)", "table_1"),
            ("[orders](somewhere.md)", "orders"),
            ("[invalid_link]", "[invalid_link]"),
            ("[](target)", ""),
            ("[weird](link) extra", "weird"),
            ("[users](#users)[products](#products)", "users"),
        ],
    )
    def test_clean_table_schema_id(self, input_str, expected_output) -> None:
        assert PyBujia._clean_table_schema_id(input_str) == expected_output

    @pytest.mark.parametrize(
        "lines, expected",
        [
            (
                ["| id | name | age |"],
                [["id", "name", "age"]],
            ),
            (
                ["| 1 | Alice | 30 |", "| 2 | Bob | 25 |"],
                [["1", "Alice", "30"], ["2", "Bob", "25"]],
            ),
            (
                [r"| a \| b | c |"],
                [["a | b", "c"]],  # Escaped pipe becomes literal
            ),
            (
                ["| x | y |", "not a row", "| z | q |"],
                [["x", "y"], ["z", "q"]],
            ),
            (
                ["| field1 | field2 |", "| val1 | val2 | val3 |"],  # Inconsistent columns
                [["field1", "field2"], ["val1", "val2", "val3"]],
            ),
            (
                ["|  a  |  b |  c  |"],
                [["a", "b", "c"]],  # Whitespace trimmed
            ),
            (
                ["Schema: something", "random text"],  # No valid data rows
                [],
            ),
            (
                ["| escaped \\| pipe | value |"],
                [["escaped | pipe", "value"]],
            ),
        ],
    )
    def test_extract_data_lines(self, lines, expected) -> None:
        result = PyBujia._extract_data_lines(lines)
        assert result == expected

    @pytest.mark.parametrize(
        "input_schema, expected_struct",
        [
            (
                {"id": "integer", "name": "string"},
                StructType(
                    [
                        StructField("id", IntegerType(), True),
                        StructField("name", StringType(), True),
                    ]
                ),
            ),
            (
                {"active": "boolean not null", "score": "integer"},
                StructType(
                    [
                        StructField("active", BooleanType(), False),
                        StructField("score", IntegerType(), True),
                    ]
                ),
            ),
            (
                {"  username  ": "  string  not null  ", " age ": " integer "},
                StructType(
                    [
                        StructField("  username  ", StringType(), False),
                        StructField(" age ", IntegerType(), True),
                    ]
                ),
            ),
        ],
    )
    def test_convert_to_struct_type(self, input_schema, expected_struct):
        result = PyBujia._convert_to_struct_type(input_schema)
        assert result.jsonValue() == expected_struct.jsonValue()

    def _write_fixture(self, tmp_path, content: str) -> str:
        path = tmp_path / "fixture.tests.md"
        path.write_text(content)
        return str(path)

    @pytest.mark.parametrize("value", ["yes", "1", "ture", ""])
    def test_invalid_boolean_raises(self, tmp_path, value) -> None:
        path = self._write_fixture(tmp_path, f"# Table: t.b\n| a `boolean` |\n| --- |\n| {value} |\n")
        fixtures = PyBujia(path, self._spark)
        with pytest.raises(DataConversionError):
            fixtures.get_table("t.b")

    def test_valid_booleans_and_null(self, tmp_path) -> None:
        path = self._write_fixture(
            tmp_path, "# Table: t.b\n| a `boolean` |\n| --- |\n| true |\n| FALSE |\n| <NULL> |\n"
        )
        assert PyBujia(path, self._spark).get_table("t.b") == [{"a": True}, {"a": False}, {"a": None}]

    @pytest.mark.parametrize(
        "rows",
        [
            "| 1 | 2\n",  # missing trailing pipe drops the last value
            "| 1 |\n",  # too few values
            "| 1 | 2 | 3 |\n",  # too many values
        ],
    )
    def test_row_width_mismatch_raises(self, tmp_path, rows) -> None:
        path = self._write_fixture(tmp_path, "# Table: t.w\n| a `integer` | b `integer` |\n| --- | --- |\n" + rows)
        with pytest.raises(DataParsingError, match="t.w"):
            PyBujia(path, self._spark)

    def test_types_row_width_mismatch_raises(self, tmp_path) -> None:
        path = self._write_fixture(tmp_path, "# Table: t.w\n| a | b |\n| --- | --- |\n| integer |\n| 1 | 2 |\n")
        with pytest.raises(DataParsingError, match="data types"):
            PyBujia(path, self._spark)

    def test_duplicated_table_raises(self, tmp_path) -> None:
        table = "# Table: t.dup\n| a `integer` |\n| --- |\n| 1 |\n\n"
        path = self._write_fixture(tmp_path, table + table)
        with pytest.raises(DataParsingError, match="more than once"):
            PyBujia(path, self._spark)

    def test_duplicated_column_raises(self, tmp_path) -> None:
        path = self._write_fixture(tmp_path, "# Table: t.c\n| a `integer` | a `string` |\n| --- | --- |\n| 1 | x |\n")
        with pytest.raises(DataParsingError, match="Duplicated column"):
            PyBujia(path, self._spark)

    @pytest.mark.parametrize(
        "result, expected",
        [
            (Decimal("10000000000000000"), Decimal("10000000000000001")),  # Lost when converted to float
            (Decimal("0.10000000000000000001"), Decimal("0.1")),
            (float("nan"), 1.0),
            (Decimal("NaN"), Decimal("1")),
        ],
    )
    def test_compare_dicts_numeric_mismatch(self, result, expected) -> None:
        with pytest.raises(AssertionError):
            compare_dicts({"x": result}, {"x": expected}, float_abs_tol=0.0)

    @pytest.mark.parametrize(
        "result, expected, tol",
        [
            (float("nan"), float("nan"), 0.0),
            (Decimal("NaN"), Decimal("NaN"), 0.0),
            (float("inf"), float("inf"), 0.0),
            (Decimal("1.0005"), 1.0, 1e-3),  # Mixed Decimal and float
            (
                Decimal("12345678901234567890123456789012.345678"),
                Decimal("12345678901234567890123456789012.345679"),
                1e-5,
            ),
        ],
    )
    def test_compare_dicts_numeric_match(self, result, expected, tol) -> None:
        compare_dicts({"x": result}, {"x": expected}, float_abs_tol=tol)

    @pytest.mark.parametrize("returned", ["hello", "my_db.table1"])  # The second one is also a fixture name
    def test_spark_method_test_returned_string(self, returned) -> None:
        spark_method_test(lambda: returned, self._fixtures, expected_result=Literal(returned))

    def test_spark_method_test_returned_string_mismatch(self) -> None:
        with pytest.raises(AssertionError, match="mismatch"):
            spark_method_test(lambda: "hello", self._fixtures, expected_result=Literal("bye"))

    def test_spark_method_test_expected_dataframe_got_other(self) -> None:
        with pytest.raises(AssertionError, match="Expected a DataFrame, got str"):
            spark_method_test(lambda: "my_db.table1", self._fixtures, expected_result="my_db.table1")

    def _xy_df(self, rows):
        return self._spark.createDataFrame(rows, "x double, y string")

    @pytest.mark.parametrize(
        "result_rows, expected_rows",
        [
            # Sorting pairs (0.00, a) with (0.00, b), but each row has a match within the tolerance
            ([(0.00, "a"), (0.01, "b")], [(0.02, "a"), (0.00, "b")]),
            ([(0.05, "a"), (-0.05, "a"), (0.06, "b")], [(0.0, "a"), (0.12, "a"), (0.0, "b")]),
        ],
    )
    def test_compare_dfs_data_close_floats_reordered(self, result_rows, expected_rows) -> None:
        compare_dfs_data(self._xy_df(result_rows), self._xy_df(expected_rows), float_abs_tol=0.1)

    @pytest.mark.parametrize(
        "result_rows, expected_rows",
        [
            ([(0.0, "a"), (0.5, "b")], [(0.0, "a"), (0.0, "b")]),  # Out of tolerance
            ([(0.0, "a"), (0.0, "a")], [(0.0, "a"), (0.3, "a")]),  # One expected row can't match two result rows
        ],
    )
    def test_compare_dfs_data_close_floats_mismatch(self, result_rows, expected_rows) -> None:
        with pytest.raises(AssertionError, match="1 result rows have no matching expected row"):
            compare_dfs_data(self._xy_df(result_rows), self._xy_df(expected_rows), float_abs_tol=0.1)

    @pytest.mark.parametrize(
        "candidates, num_right, expected",
        [
            ([[0, 1], [0]], 2, [1, 0]),  # Needs an augmenting path: left 0 gives up right 0
            ([[0], [0]], 1, [0, None]),
            ([[1, 2], [0, 1], [0]], 3, [2, 1, 0]),  # Augmenting path of length 3
            ([[], [0]], 1, [None, 0]),
            ([], 0, []),
        ],
    )
    def test_max_bipartite_matching(self, candidates, num_right, expected) -> None:
        assert _max_bipartite_matching(candidates, num_right) == expected

    @staticmethod
    def _one_column_schema(data_type) -> StructType:
        return StructType([StructField("c", data_type, True)])

    @pytest.mark.parametrize(
        "result_type, expected_type",
        [
            (  # Struct field nullability
                StructType([StructField("a", IntegerType(), True)]),
                StructType([StructField("a", IntegerType(), False)]),
            ),
            (ArrayType(IntegerType(), True), ArrayType(IntegerType(), False)),  # Array elements
            (MapType(StringType(), IntegerType(), True), MapType(StringType(), IntegerType(), False)),  # Map values
            (  # Struct nested inside an array
                ArrayType(StructType([StructField("a", IntegerType(), True)]), True),
                ArrayType(StructType([StructField("a", IntegerType(), False)]), True),
            ),
        ],
    )
    def test_compare_dfs_schemas_nested_nullability(self, result_type, expected_type) -> None:
        result_schema = self._one_column_schema(result_type)
        expected_schema = self._one_column_schema(expected_type)
        with pytest.raises(AssertionError, match="First difference: \\('c'"):
            compare_dfs_schemas(result_schema, expected_schema, check_nullability=True)
        compare_dfs_schemas(result_schema, expected_schema, check_nullability=False)

    @pytest.mark.parametrize("check_nullability", [True, False])
    def test_compare_dfs_schemas_nested_type_mismatch(self, check_nullability) -> None:
        result_schema = self._one_column_schema(StructType([StructField("a", IntegerType(), True)]))
        expected_schema = self._one_column_schema(StructType([StructField("a", LongType(), True)]))
        with pytest.raises(AssertionError, match="Schemas mismatch found"):
            compare_dfs_schemas(result_schema, expected_schema, check_nullability=check_nullability)

    @pytest.mark.parametrize("method", ["get_schema", "get_table", "get_dataframe"])
    def test_missing_table_raises_table_not_found(self, method) -> None:
        with pytest.raises(TableNotFoundError, match="my_db.missing"):
            getattr(self._fixtures, method)("my_db.missing")

    def test_get_spark_session_warns_when_warehouse_dir_ignored(self, tmp_path) -> None:
        current_dir = self._spark.sparkContext.getConf().get("spark.sql.warehouse.dir")
        assert current_dir is not None
        with pytest.warns(UserWarning, match="warehouse_dir .* is ignored"):
            session = get_spark_session(str(tmp_path / "other-warehouse"))
        assert session is self._spark

        # New databases must still go to the directory in use (Spark 3.0 used to switch them)
        session.sql("CREATE DATABASE IF NOT EXISTS warehouse_probe_db")
        try:
            rows = session.sql("DESCRIBE DATABASE warehouse_probe_db").collect()
            location = next(row[1] for row in rows if row[0] == "Location")
            assert location.removeprefix("file:").startswith(current_dir.removeprefix("file:"))
        finally:
            session.sql("DROP DATABASE IF EXISTS warehouse_probe_db CASCADE")

    def test_get_spark_session_no_warning_for_current_warehouse_dir(self) -> None:
        current_dir = self._spark.sparkContext.getConf().get("spark.sql.warehouse.dir")
        assert current_dir is not None
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            get_spark_session(current_dir)  # file: URI form
            get_spark_session(current_dir.removeprefix("file:"))  # Plain path form
        # Only pybujia's own warning matters: some pyspark versions warn about their internals here
        assert not [w for w in caught if "is ignored" in str(w.message)]

    def test_get_spark_session_without_dir_reuses_session_silently(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            session = get_spark_session()
        assert session is self._spark
        assert not [w for w in caught if "is ignored" in str(w.message)]

    def test_spark_job_test_keeps_output_that_is_input_in_other_case(self, tmp_path) -> None:
        path = self._write_fixture(
            tmp_path,
            "# Table: case_db.events\n| id `integer` |\n| --- |\n| 1 |\n\n"
            "# Table: CASE_DB.EVENTS__expected\n| id `integer` |\n| --- |\n| 1 |\n",
        )
        # Spark resolves names case-insensitively: the output is the input table, so it must not be dropped
        spark_job_test(
            self._spark,
            [("case_db", "events")],
            [("CASE_DB", "EVENTS")],
            lambda: None,
            PyBujia(path, self._spark),
        )

    @pytest.mark.parametrize(
        "result_rows, expected_rows",
        [
            ([(0.00, [1, 2], ("a", 1)), (0.01, [3], ("b", 2))], [(0.02, [1, 2], ("a", 1)), (0.00, [3], ("b", 2))]),
        ],
    )
    def test_compare_dfs_data_close_floats_with_nested_columns(self, result_rows, expected_rows) -> None:
        schema = "x double, arr array<int>, s struct<k: string, v: int>"
        compare_dfs_data(
            self._spark.createDataFrame(result_rows, schema),
            self._spark.createDataFrame(expected_rows, schema),
            float_abs_tol=0.1,
        )

    def test_compare_dfs_data_matching_skipped_above_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(pybujia.helpers, "MAX_ROW_MATCHING_COMPARISONS", 1)
        result = self._xy_df([(0.00, "a"), (0.01, "a")])
        expected = self._xy_df([(0.5, "a"), (0.6, "a")])
        with pytest.raises(AssertionError, match="Matching rows one-to-one was skipped"):
            compare_dfs_data(result, expected, float_abs_tol=0.1)
