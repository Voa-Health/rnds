import hashlib
import io
import json
import os
import tarfile
from importlib import import_module
from pathlib import Path
from stat import S_IMODE
from types import ModuleType

import pytest

from scripts._manutencao_quality import _check_release_versions


def _criar_repositorio_teste(root: Path, pin: str) -> None:
    pacote = root / "src" / "rnds"
    pacote.mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "rnds"\nversion = "0.2.0"\n',
        encoding="utf-8",
    )
    (pacote / "__init__.py").write_text('__version__ = "0.2.0"\n', encoding="utf-8")
    (root / "server.json").write_text(
        json.dumps(
            {
                "version": "0.2.0",
                "packages": [
                    {
                        "identifier": "rnds",
                        "version": "0.2.0",
                        "runtimeArguments": [
                            {"name": "--with", "value": pin},
                            {"name": "--with", "value": "outro-pacote==9.9.9"},
                        ],
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def test_versoes_inconsistentes_no_registro_sao_rejeitadas(tmp_path: Path) -> None:
    pacote = tmp_path / "src" / "rnds"
    pacote.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "rnds"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (pacote / "__init__.py").write_text('__version__ = "0.1.0"\n', encoding="utf-8")
    (tmp_path / "server.json").write_text(
        json.dumps(
            {
                "version": "0.1.0",
                "packages": [{"identifier": "rnds", "version": "0.1.1"}],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    assert not _check_release_versions(tmp_path)


def test_pin_desatualizado_e_rejeitado_com_versoes_alinhadas(tmp_path: Path) -> None:
    _criar_repositorio_teste(tmp_path, "rnds[mcp]==0.1.0")

    assert not _check_release_versions(tmp_path)


def test_pin_alinhado_e_outro_pacote_sao_aceitos(tmp_path: Path) -> None:
    _criar_repositorio_teste(tmp_path, "rnds[mcp]==0.2.0")

    assert _check_release_versions(tmp_path)


@pytest.fixture
def manutencao(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    modulo = import_module("manutencao")
    monkeypatch.setattr(modulo, "MANIFESTO", tmp_path / "manifesto.json")
    monkeypatch.setattr(modulo, "FONTE", tmp_path / "pacote.json")
    monkeypatch.setattr(modulo, "NOMES_PATH", tmp_path)
    return modulo


def _pacote_sintetico() -> bytes:
    saida = io.BytesIO()
    conteudo = b'{"canonical":"https://example.test/fhir","license":"CC0-1.0"}'
    with tarfile.open(fileobj=saida, mode="w:gz") as arquivo:
        membro = tarfile.TarInfo("package/package.json")
        membro.size = len(conteudo)
        arquivo.addfile(membro, io.BytesIO(conteudo))
    return saida.getvalue()


@pytest.mark.parametrize(
    "cenario, erro",
    [
        ("valido", ""),
        ("pacote_modificado", "SHA-256 da fonte pacote"),
        ("naming_modificado", "SHA-256 da fonte cnes"),
        ("vazio", "SHA-256 da fonte cnes"),
        ("tipo_invalido", "Fonte NamingSystem inválida: cnes"),
        ("cabecalho_acima_do_limite", "excede o tamanho máximo"),
        ("corpo_acima_do_limite", "excede o tamanho máximo"),
    ],
)
def test_fonte_valida_antes_de_substituir_arquivos(
    manutencao: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    cenario: str,
    erro: str,
) -> None:
    pacote = _pacote_sintetico()
    sha256 = hashlib.sha256(pacote).hexdigest()
    monkeypatch.setattr(manutencao, "PACOTE_SHA256", sha256)
    monkeypatch.setattr(import_module("_rnds_data"), "PACOTE_SHA256", sha256)
    recursos = {
        nome: json.dumps({"resourceType": "NamingSystem", "id": nome}).encode()
        for nome in manutencao.NOMES
    }
    if cenario == "tipo_invalido":
        recursos["cnes"] = b"[]"
    conteudos = {"pacote": pacote, **recursos}
    urls = {
        "pacote": manutencao.PACOTE_URL,
        **{nome: manutencao.URL_NAMINGSYSTEM.format(nome) for nome in recursos},
    }
    manifesto = {
        nome: {
            "url": url,
            "sha256": hashlib.sha256(conteudos[nome]).hexdigest(),
            "max_bytes": len(conteudos[nome]),
        }
        for nome, url in urls.items()
    }
    manutencao.MANIFESTO.write_text(json.dumps(manifesto), encoding="utf-8")
    destinos = {
        "pacote": manutencao.FONTE,
        **{nome: manutencao.NOMES_PATH / f"NamingSystem-{nome}.json" for nome in recursos},
    }
    for nome, destino in destinos.items():
        destino.write_bytes(nome.encode())
    leituras = {}
    if cenario == "pacote_modificado":
        conteudos["pacote"] = b"X" + pacote[1:]
    if cenario == "naming_modificado":
        conteudos["cnes"] = recursos["cnes"].replace(b"cnes", b"abcd")
    if cenario == "vazio":
        conteudos["cnes"] = b""
    if cenario in {"cabecalho_acima_do_limite", "corpo_acima_do_limite"}:
        conteudos["cnes"] += b" " * 100

    def abrir(url: str, *, timeout: int) -> io.BytesIO:
        nome = next(chave for chave, esperado in urls.items() if url == esperado)

        class Resposta(io.BytesIO):
            headers: dict[str, str]

            def read(self, tamanho: int = -1) -> bytes:
                leituras[nome] = tamanho
                return super().read(tamanho)

        resposta = Resposta(conteudos[nome])
        resposta.headers = {}
        if nome == "cnes" and cenario == "cabecalho_acima_do_limite":
            resposta.headers["Content-Length"] = str(len(conteudos[nome]))
        return resposta

    monkeypatch.setattr(manutencao.urllib.request, "urlopen", abrir)
    if erro:
        assert manutencao.main(["fonte"]) == 1
        assert erro in caplog.text
        for nome, destino in destinos.items():
            assert destino.read_bytes() == nome.encode()
        if cenario == "cabecalho_acima_do_limite":
            assert "cnes" not in leituras
        if cenario == "corpo_acima_do_limite":
            assert leituras["cnes"] == len(recursos["cnes"]) + 1
    else:
        existente = destinos["pacote"]
        novo = destinos["cnes"]
        existente.chmod(0o604)
        novo.unlink()
        anterior = os.umask(0o027)
        try:
            assert manutencao.main(["fonte"]) == 0
        finally:
            os.umask(anterior)
        assert S_IMODE(existente.stat().st_mode) == 0o604
        assert S_IMODE(novo.stat().st_mode) == 0o640
        assert json.loads(destinos["pacote"].read_bytes())["metadata"]["sha256"] == sha256
        for nome, conteudo in recursos.items():
            assert destinos[nome].read_bytes() == manutencao._json_bytes(json.loads(conteudo))
    assert set(manutencao.NOMES_PATH.iterdir()) == {manutencao.MANIFESTO, *destinos.values()}


@pytest.mark.parametrize("alteracao", ["ausente", "hash_do_pacote", "limite", "url", "repetido"])
def test_verificar_rejeita_manifesto_invalido(
    manutencao: ModuleType,
    caplog: pytest.LogCaptureFixture,
    alteracao: str,
) -> None:
    dados = json.loads((manutencao.ROOT / "scripts/fontes/manifesto.json").read_bytes())
    if alteracao == "ausente":
        del dados["cnes"]
    if alteracao == "hash_do_pacote":
        dados["pacote"]["sha256"] = "0" * 64
    if alteracao == "limite":
        dados["cpf"]["max_bytes"] = True
    if alteracao == "url":
        dados["cns"]["url"] = "https://example.test/"
    texto = json.dumps(dados)
    if alteracao == "repetido":
        texto = texto[:-1] + ', "pacote": ' + json.dumps(dados["pacote"]) + "}"
    manutencao.MANIFESTO.write_text(texto, encoding="utf-8")

    assert manutencao.main(["verificar"]) == 1
    assert "manifesto" in caplog.text
