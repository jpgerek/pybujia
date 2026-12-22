# Changelog

Each release on GitHub starts with its section from this file. Add a `## <version>` section before pushing the release tag.

## 0.2.0

### Behaviour changes

These can make existing tests fail. In most cases the test was passing or failing for the wrong reason before.

- Fixtures fail to load with `DataParsingError` when a row has more or fewer values than the header (including a row missing its closing `|`), when the types row has the wrong number of types, or when a table or a column name appears twice.
- An unknown boolean value, like `yes` or a typo, raises `DataConversionError` instead of becoming NULL. Only `true`, `false` (any case) and the null literal are accepted.
- `spark_job_test` drops output tables before running the job, so a job that doesn't write its output fails instead of passing against data left by an earlier test. Outputs that are also inputs are kept.
- `spark_method_test` compares the strings a method returns as plain strings. Only expected values are looked up as fixture names. A non-DataFrame result where a DataFrame is expected fails with a clear message.
- `PyBujia.get_schema` raises `TableNotFoundError` for an unknown table instead of `KeyError`. `TableNotFoundError` isn't a `KeyError` subclass.
- With nullability checks on, which is the default for `compare_dfs`, schema comparison also checks nested nullability: struct fields, array elements and map values.
- A data mismatch in `compare_dfs_data` reports the unmatched result and expected rows instead of `Mismatch in row number: N`.
- `get_spark_session` gives a `UserWarning` when a session already exists and the requested `warehouse_dir` is ignored. Called without a `warehouse_dir`, it reuses an existing session without warning.

### Fixes

- Decimal values are compared with Decimal arithmetic instead of being converted to float, so distinct decimals no longer compare equal.
- NaN compares equal to NaN.
- Rows whose floats are equal within the tolerance but sort in a different order no longer fail the comparison: rows are paired one-to-one. Above `MAX_ROW_MATCHING_COMPARISONS` comparisons (1,000,000) the pairing is skipped and the comparison fails.
- On pyspark 3.0, reusing a session with a different `warehouse_dir` no longer puts new databases in the new directory.
- The user retention example counts distinct users: July has 2 retained users, not 8.

### Other changes

- CI tests pyspark 3.0, the minimum version, with Python 3.9, and pyspark 4.3, the latest release, with Python 3.13.
- Building the package requires setuptools 77 or later.
- The README explains how to share one Spark session across test files with a `conftest.py`, and its example fixture loads again.

## 0.1.0

First release.
