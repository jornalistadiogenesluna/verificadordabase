"""Motor analítico DuckDB seguro para leitura colunar de microdados Parquet (ex.: Censo Escolar INEP).

Princípios de segurança e integridade (DBA):
- NUNCA interpola input do usuário em SQL (usa prepared statements + allowlist de colunas).
- NUNCA abre `:memory:` com `read_only=True` (que falha no DuckDB).
- NUNCA mascara erro ou ausência de partição retornando 0: lança `DataUnavailableError`.
- Suporta particionamento Hive (`ano=YYYY/*.parquet` e `ano=YYYY/sg_uf=XX/*.parquet`).
"""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import duckdb


ALLOWED_METRIC_COLUMNS = frozenset(
    {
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
    }
)

VALID_UFS = frozenset(
    {
        "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA",
        "MG", "MS", "MT", "PA", "PB", "PE", "PI", "PR", "RJ", "RN",
        "RO", "RR", "RS", "SC", "SE", "SP", "TO", "BR",
    }
)


class DataUnavailableError(RuntimeError):
    """Lançada quando os microdados Parquet não existem localmente ou não contêm a partição solicitada."""


@dataclass(frozen=True)
class CensoQueryResult:
    ano: int
    uf: str
    coluna: str
    total: int
    escolas_contabilizadas: int
    arquivos_lidos: int
    sha256_resultado: str
    parquet_glob: str


class DuckDBCensoEscolarEngine:
    """Executor analítico colunar sobre arquivos Parquet particionados do Censo Escolar (INEP)."""

    def __init__(self, parquet_dir: Path):
        self.parquet_dir = Path(parquet_dir).resolve()

    def available_years(self) -> List[int]:
        if not self.parquet_dir.exists():
            return []
        years: List[int] = []
        for entry in self.parquet_dir.iterdir():
            if entry.is_dir() and entry.name.startswith("ano="):
                raw_year = entry.name.split("=", 1)[1]
                if raw_year.isdigit():
                    years.append(int(raw_year))
        return sorted(years)

    def _resolve_year_files(self, ano: int) -> List[Path]:
        if not isinstance(ano, int) or not (2000 <= ano <= 2035):
            raise ValueError(f"Ano inválido para consulta censitária: {ano}")

        year_dir = (self.parquet_dir / f"ano={ano}").resolve()
        # Garante proteção contra path traversal
        if self.parquet_dir not in year_dir.parents:
            raise ValueError("Caminho de partição fora do diretório autorizado.")

        if not year_dir.exists():
            raise DataUnavailableError(
                f"Partição local de microdados do Censo Escolar não encontrada para o ano {ano} em '{year_dir}'. "
                "Execute o pipeline ETL (app/etl/inep_censo_to_parquet.py) antes de consultar microdados."
            )

        files = sorted(year_dir.rglob("*.parquet"))
        if not files:
            raise DataUnavailableError(
                f"Nenhum arquivo .parquet encontrado na partição de {ano} ('{year_dir}')."
            )
        return files

    def somar_matriculas(
        self,
        ano: int,
        uf: str = "BR",
        etapa_coluna: str = "qt_mat_bas",
    ) -> CensoQueryResult:
        """Soma matrículas/docentes com allowlist de coluna e consulta parametrizada."""
        uf_norm = uf.strip().upper()
        if uf_norm not in VALID_UFS:
            raise ValueError(f"UF inválida: '{uf}'.")

        if etapa_coluna not in ALLOWED_METRIC_COLUMNS:
            raise ValueError(
                f"Coluna '{etapa_coluna}' não permitida. Permitidas: {sorted(ALLOWED_METRIC_COLUMNS)}"
            )

        parquet_files = self._resolve_year_files(ano)
        glob_pattern = str((self.parquet_dir / f"ano={ano}" / "**" / "*.parquet").as_posix())

        con = duckdb.connect(database=":memory:")
        try:
            # Verifica se a coluna existe no schema real dos arquivos antes de agregar
            schema_rows = con.execute(
                "DESCRIBE SELECT * FROM read_parquet(?, hive_partitioning=true) LIMIT 0",
                [glob_pattern],
            ).fetchall()
            available_cols = {row[0].lower() for row in schema_rows}
            if etapa_coluna.lower() not in available_cols:
                raise DataUnavailableError(
                    f"Coluna '{etapa_coluna}' ausente no schema Parquet de {ano}. "
                    f"Colunas disponíveis: {sorted(available_cols)}"
                )

            # etapa_coluna já validada contra ALLOWED_METRIC_COLUMNS (frozenset estrito)
            if uf_norm == "BR":
                sql = f"""
                    SELECT
                        COALESCE(SUM(CAST("{etapa_coluna}" AS BIGINT)), 0) AS total,
                        COUNT(*) AS registros
                    FROM read_parquet(?, hive_partitioning=true)
                """
                row = con.execute(sql, [glob_pattern]).fetchone()
            else:
                if "sg_uf" not in available_cols:
                    raise DataUnavailableError(
                        f"Coluna 'sg_uf' ausente no schema Parquet de {ano}; impossível filtrar por UF."
                    )
                sql = f"""
                    SELECT
                        COALESCE(SUM(CAST("{etapa_coluna}" AS BIGINT)), 0) AS total,
                        COUNT(*) AS registros
                    FROM read_parquet(?, hive_partitioning=true)
                    WHERE UPPER(CAST(sg_uf AS VARCHAR)) = ?
                """
                row = con.execute(sql, [glob_pattern, uf_norm]).fetchone()

            if row is None or int(row[1]) == 0:
                raise DataUnavailableError(
                    f"Nenhum registro encontrado no Parquet do Censo Escolar {ano} para UF={uf_norm}."
                )

            total = int(row[0])
            registros = int(row[1])
            payload_canonical = json.dumps(
                {
                    "ano": ano,
                    "uf": uf_norm,
                    "coluna": etapa_coluna,
                    "total": total,
                    "registros": registros,
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")

            return CensoQueryResult(
                ano=ano,
                uf=uf_norm,
                coluna=etapa_coluna,
                total=total,
                escolas_contabilizadas=registros,
                arquivos_lidos=len(parquet_files),
                sha256_resultado=hashlib.sha256(payload_canonical).hexdigest(),
                parquet_glob=glob_pattern,
            )
        finally:
            con.close()

    def health_status(self) -> Dict[str, Any]:
        years = self.available_years()
        return {
            "parquet_dir": str(self.parquet_dir),
            "exists": self.parquet_dir.exists(),
            "available_years": years,
            "ready": len(years) > 0,
        }
