"""Pipeline ETL real: converte CSV oficial do Censo Escolar (INEP) para Parquet particionado por ano e UF (Hive).

Uso:
    uv run python -m app.etl.inep_censo_to_parquet --csv caminho/microdados_ed_basica_2024.csv --ano 2024 --output data/parquet/censo_escolar
"""

import argparse
from pathlib import Path
from typing import Dict

import duckdb


CANONICAL_COLUMNS = [
    "sg_uf",
    "co_municipio",
    "co_entidade",
    "qt_mat_bas",
    "qt_mat_inf",
    "qt_mat_inf_cre",
    "qt_mat_inf_pre",
    "qt_mat_fund",
    "qt_mat_med",
    "qt_mat_eja",
    "qt_mat_prof",
    "qt_mat_esp",
    "qt_doc_bas",
    "qt_tur_bas",
]


def convert_inep_csv_to_parquet(
    csv_path: Path,
    ano: int,
    output_dir: Path,
    delimiter: str = ";",
) -> Dict[str, int]:
    """Lê CSV bruto do INEP, normaliza nomes de colunas para snake_case e exporta Parquet particionado."""
    csv_resolved = Path(csv_path).resolve()
    if not csv_resolved.exists():
        raise FileNotFoundError(f"Arquivo CSV não encontrado: {csv_resolved}")
    if not (2000 <= ano <= 2035):
        raise ValueError(f"Ano inválido: {ano}")

    target_year_dir = Path(output_dir).resolve() / f"ano={ano}"
    target_year_dir.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(database=":memory:")
    try:
        if len(delimiter) != 1:
            raise ValueError("Delimitador CSV deve ter exatamente 1 caractere.")

        # Usa Relational API nativa do DuckDB para ler o CSV sem interpolação de caminho em SQL
        raw_rel = con.read_csv(
            str(csv_resolved),
            delimiter=delimiter,
            header=True,
            ignore_errors=True,
        )
        con.register("raw_censo", raw_rel)

        desc = con.execute("DESCRIBE raw_censo").fetchall()
        source_map = {row[0].lower(): row[0] for row in desc}

        if "sg_uf" not in source_map:
            raise ValueError(
                f"Coluna obrigatória 'SG_UF' ausente no CSV. Colunas detectadas: {sorted(source_map.keys())[:15]}"
            )

        select_exprs = []
        for col in CANONICAL_COLUMNS:
            if col in source_map:
                orig = source_map[col].replace('"', '""')
                if col == "sg_uf":
                    select_exprs.append(f'UPPER(TRIM(CAST("{orig}" AS VARCHAR))) AS sg_uf')
                elif col in ("co_municipio", "co_entidade"):
                    select_exprs.append(f'TRY_CAST("{orig}" AS BIGINT) AS {col}')
                else:
                    select_exprs.append(f'COALESCE(TRY_CAST("{orig}" AS BIGINT), 0) AS {col}')
            else:
                select_exprs.append(f"CAST(0 AS BIGINT) AS {col}")

        select_sql = ",\n    ".join(select_exprs)
        con.execute(
            f"""
            CREATE TEMP VIEW v_censo AS
            SELECT
                {select_sql}
            FROM raw_censo
            WHERE sg_uf IS NOT NULL AND LENGTH(sg_uf) = 2
            """
        )

        row_count, total_mat_bas = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(qt_mat_bas), 0) FROM v_censo"
        ).fetchone()

        out_posix = target_year_dir.as_posix().replace("'", "''")
        con.execute(
            f"""
            COPY v_censo
            TO '{out_posix}'
            (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY (sg_uf), OVERWRITE_OR_IGNORE 1)
            """
        )

        return {
            "ano": ano,
            "escolas_processadas": int(row_count),
            "total_qt_mat_bas": int(total_mat_bas),
        }
    finally:
        con.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="ETL INEP Censo Escolar (CSV -> Parquet particionado).")
    parser.add_argument("--csv", required=True, type=Path, help="Caminho para o CSV bruto do INEP")
    parser.add_argument("--ano", required=True, type=int, help="Ano de referência do Censo (ex.: 2024)")
    parser.add_argument(
        "--output",
        default=Path("data/parquet/censo_escolar"),
        type=Path,
        help="Diretório raiz de saída dos arquivos Parquet",
    )
    parser.add_argument("--delim", default=";", help="Delimitador do CSV (padrão ';')")
    args = parser.parse_args()

    stats = convert_inep_csv_to_parquet(args.csv, args.ano, args.output, delimiter=args.delim)
    print(f"ETL concluído com sucesso: {stats}")


if __name__ == "__main__":
    main()
