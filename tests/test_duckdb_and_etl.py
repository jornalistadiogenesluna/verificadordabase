"""Testes do motor DuckDB + ETL Parquet: segurança contra SQL Injection, allowlist e ausência de partição."""

import pytest

from app.db.duckdb_engine import DataUnavailableError, DuckDBCensoEscolarEngine
from app.etl.inep_censo_to_parquet import convert_inep_csv_to_parquet


def test_etl_and_duckdb_query_end_to_end(tmp_path):
    csv_file = tmp_path / "microdados_2024.csv"
    csv_file.write_text(
        "SG_UF;CO_MUNICIPIO;CO_ENTIDADE;QT_MAT_BAS;QT_MAT_MED;QT_DOC_BAS\n"
        "SP;3550308;1001;500;120;30\n"
        "SP;3509502;1002;300;80;20\n"
        "RJ;3304557;2001;400;100;25\n",
        encoding="utf-8",
    )

    parquet_root = tmp_path / "parquet" / "censo_escolar"
    stats = convert_inep_csv_to_parquet(csv_file, ano=2024, output_dir=parquet_root)
    assert stats["escolas_processadas"] == 3
    assert stats["total_qt_mat_bas"] == 1200

    engine = DuckDBCensoEscolarEngine(parquet_root)
    assert engine.available_years() == [2024]

    sp_res = engine.somar_matriculas(ano=2024, uf="SP", etapa_coluna="qt_mat_bas")
    assert sp_res.total == 800
    assert sp_res.escolas_contabilizadas == 2

    br_res = engine.somar_matriculas(ano=2024, uf="BR", etapa_coluna="qt_mat_med")
    assert br_res.total == 300
    assert br_res.escolas_contabilizadas == 3


def test_duckdb_blocks_sql_injection_and_invalid_columns(tmp_path):
    engine = DuckDBCensoEscolarEngine(tmp_path / "parquet")

    with pytest.raises(ValueError):
        engine.somar_matriculas(ano=2024, uf="SP' OR '1'='1", etapa_coluna="qt_mat_bas")

    with pytest.raises(ValueError):
        engine.somar_matriculas(ano=2024, uf="SP", etapa_coluna="qt_mat_bas); DROP TABLE x; --")


def test_duckdb_missing_partition_raises_not_zero(tmp_path):
    # Garante que ausência de partição nunca retorna 0 falso
    engine = DuckDBCensoEscolarEngine(tmp_path / "nao_existe")
    with pytest.raises(DataUnavailableError):
        engine.somar_matriculas(ano=2024, uf="SP", etapa_coluna="qt_mat_bas")
