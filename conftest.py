from typing import Iterator

import pytest

from pybujia.helpers import get_spark_session

from pyspark.sql import SparkSession


@pytest.fixture(scope="session", autouse=True)
def spark_session(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SparkSession]:
    """One Spark session, with one warehouse directory, for the whole test run.

    Spark keeps the first session's warehouse directory for the life of the process, so
    test classes share this session: they call get_spark_session() without a directory.
    It's created before any test class is set up, and stopped after the last one.
    """
    spark = get_spark_session(str(tmp_path_factory.mktemp("pyspark-warehouse")))
    yield spark
    spark.stop()
