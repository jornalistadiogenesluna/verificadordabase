"""Testes de integração da API FastAPI + conectores com MockTransport + SQLite + Frontend."""

import hashlib
import json

from fastapi.testclient import TestClient
import httpx

from app.config import Settings
from app.main import create_app


def _build_mock_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "bcdata.sgs.432" in url:
            body = json.dumps([{"data": "28/12/2026", "valor": "15.00"}]).encode("utf-8")
            return httpx.Response(200, content=body, headers={"content-type": "application/json"})

        if "apisidra.ibge.gov.br/values/t/4099" in url:
            body = json.dumps(
                [
                    {"D1N": "Brasil", "D2N": "Variável", "D3N": "Trimestre", "V": "Valor"},
                    {
                        "D1N": "Brasil",
                        "D2N": "Taxa de desocupação",
                        "D3C": "202603",
                        "D3N": "3º trimestre 2026",
                        "V": "5.2",
                        "MN": "%",
                    },
                ]
            ).encode("utf-8")
            return httpx.Response(200, content=body, headers={"content-type": "application/json"})

        return httpx.Response(404, json={"error": "not mocked"})

    return httpx.MockTransport(handler)


def test_api_check_bcb_ibge_history_and_frontend(tmp_path):
    cfg = Settings(
        sqlite_db_path=tmp_path / "api_test.db",
        duckdb_parquet_dir=tmp_path / "parquet",
        transparencia_api_key="",
    )
    app = create_app(custom_settings=cfg, http_transport=_build_mock_transport())

    with TestClient(app) as client:
        # 1. Frontend servido com headers de segurança
        home = client.get("/")
        assert home.status_code == 200
        assert "verificaDaBase" in home.text
        assert home.headers["x-content-type-options"] == "nosniff"

        # 2. Health check
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        # 3. Selic (Verdade + hash SHA-256 exato dos bytes brutos)
        r_selic = client.post("/api/v1/check", json={"claim": "A taxa Selic hoje está em 15% ao ano."})
        assert r_selic.status_code == 200
        data_selic = r_selic.json()
        assert data_selic["classificacao"] == "Verdade"
        assert data_selic["trilha_auditoria"]["origem_dado"] == "API_OFICIAL_AO_VIVO"
        expected_bytes = json.dumps([{"data": "28/12/2026", "valor": "15.00"}]).encode("utf-8")
        assert data_selic["trilha_auditoria"]["sha256_payload_bruto"] == hashlib.sha256(expected_bytes).hexdigest()

        # 4. Segunda consulta da Selic (Falso > 30%) deve vir do CACHE_L1_SQLITE
        r_selic_false = client.post("/api/v1/check", json={"claim": "A taxa Selic caiu para 2% ao ano."})
        assert r_selic_false.status_code == 200
        assert r_selic_false.json()["classificacao"] == "Falso"
        assert r_selic_false.json()["trilha_auditoria"]["origem_dado"] == "CACHE_L1_SQLITE"

        # 5. IBGE SIDRA PNAD — valida correção do campo D3N ("3º trimestre 2026", não "Brasil")
        r_ibge = client.post("/api/v1/check", json={"claim": "A taxa de desemprego no Brasil está em 5,2%."})
        assert r_ibge.status_code == 200
        data_ibge = r_ibge.json()
        assert data_ibge["classificacao"] == "Verdade"
        assert "3º trimestre 2026" in data_ibge["parametro_oficial"]

        # 6. Alegação sem lastro -> Não Verificável
        r_unv = client.post("/api/v1/check", json={"claim": "O candidato jantou secretamente com banqueiros."})
        assert r_unv.status_code == 200
        assert r_unv.json()["classificacao"] == "Não Verificável por Fonte Oficial"

        # 7. Histórico e detalhe da auditoria persistida no SQLite
        hist = client.get("/api/v1/history?limit=10")
        assert hist.status_code == 200
        items = hist.json()
        assert len(items) == 4

        audit_id = data_selic["audit_id"]
        detail = client.get(f"/api/v1/audit/{audit_id}")
        assert detail.status_code == 200
        assert detail.json()["raw_sha256"] == data_selic["trilha_auditoria"]["sha256_payload_bruto"]

        # 8. Endpoint da calculadora contábil
        budget = client.post(
            "/api/v1/budget/audit",
            json={
                "alegado_valor": 8_000_000_000,
                "dotacao": 8_200_000_000,
                "empenhado": 7_950_000_000,
                "liquidado": 3_100_000_000,
                "pago": 2_850_000_000,
            },
        )
        assert budget.status_code == 200
        assert budget.json()["classificacao"] == "Impreciso"
