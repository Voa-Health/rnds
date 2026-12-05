"""Gere dados locais e verifique os padrões do repositório."""

# ruff: noqa: E402

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import urllib.request
from contextlib import ExitStack
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _manutencao_quality import verificar as verificar_repositorio
from _rnds_data import (
    FONTE,
    IG_VERSION,
    NOMES,
    NOMES_PATH,
    PACOTE_SHA256,
    PACOTE_URL,
    _json_bytes,
    compilar,
    extrair_pacote,
)

from rnds._mcp_metadata import FERRAMENTAS
from rnds.validacao import CODIGOS

OUT_CODIGOS = ROOT / "src" / "rnds" / "_data" / "codigos.json"
OUT_DOC = ROOT / "docs" / "codigos.md"
OUT_FERRAMENTAS = ROOT / "tests" / "ferramentas.json"
MANIFESTO = NOMES_PATH / "manifesto.json"
URL_NAMINGSYSTEM = "https://rnds-fhir.saude.gov.br/NamingSystem-{}.json"


@dataclass(frozen=True)
class _Fonte:
    """Identifique uma fonte oficial e os limites do download."""

    url: str
    sha256: str
    max_bytes: int


def _sem_chaves_repetidas(pares: list[tuple[str, object]]) -> dict[str, object]:
    """Rejeite entradas ambíguas no manifesto."""
    dados = dict(pares)
    if len(dados) != len(pares):
        raise ValueError("Chave repetida no manifesto de fontes.")
    return dados


def _ler_manifesto() -> dict[str, _Fonte]:
    """Confira a lista completa de origens, hashes e tamanhos aceitos."""
    dados = json.loads(
        MANIFESTO.read_text(encoding="utf-8"), object_pairs_hook=_sem_chaves_repetidas
    )
    urls = {"pacote": PACOTE_URL, **{nome: URL_NAMINGSYSTEM.format(nome) for nome in NOMES}}
    if not isinstance(dados, dict) or dados.keys() != urls.keys():
        raise ValueError("O manifesto deve listar o pacote e todos os NamingSystems.")
    fontes = {}
    for nome, url in urls.items():
        entrada = dados[nome]
        if not isinstance(entrada, dict) or set(entrada) != {"url", "sha256", "max_bytes"}:
            raise ValueError(f"Entrada inválida no manifesto de fontes: {nome}.")
        sha256, max_bytes = entrada["sha256"], entrada["max_bytes"]
        if (
            entrada["url"] != url
            or not isinstance(sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", sha256) is None
            or type(max_bytes) is not int
            or not 0 < max_bytes < sys.maxsize
        ):
            raise ValueError(f"URL, SHA-256 ou tamanho inválido no manifesto: {nome}.")
        fontes[nome] = _Fonte(url, sha256, max_bytes)
    if fontes["pacote"].sha256 != PACOTE_SHA256:
        raise ValueError("O SHA-256 do pacote no manifesto não corresponde ao valor fixado.")
    return fontes


def _verificar_ambientes() -> bool:
    """Confira a estrutura e as 27 bases estaduais versionadas."""
    dados = json.loads((ROOT / "src/rnds/_data/ambientes.json").read_text(encoding="utf-8"))
    ufs = "ac al ap am ba ce df es go ma mt ms mg pa pb pr pe pi rj rn rs ro rr sc sp se to"
    esperado = {
        "homologacao": {
            "auth": "https://ehr-auth-hmg.saude.gov.br/api",
            "ehr": "https://ehr-services.hmg.saude.gov.br/api",
        },
        "producao": {"auth": "https://ehr-auth.saude.gov.br/api"},
        "ufs": {uf: f"https://{uf}-ehr-services.saude.gov.br/api" for uf in ufs.split()},
    }
    if dados != esperado:
        logging.error("Endereços RNDS inválidos.")
        return False
    return True


def _baixar(url: str, limite: int) -> bytes:
    """Baixe uma fonte pública com limites de tempo e tamanho."""
    with urllib.request.urlopen(url, timeout=120) as resposta:
        tamanho = resposta.headers.get("Content-Length")
        if tamanho is not None and int(tamanho) > limite:
            raise ValueError("A fonte excede o tamanho máximo.")
        conteudo = resposta.read(limite + 1)
        if len(conteudo) > limite:
            raise ValueError("A fonte excede o tamanho máximo.")
        return conteudo


def _baixar_fonte(fonte: _Fonte, nome: str) -> bytes:
    """Confira o SHA-256 dos bytes recebidos antes de interpretar a fonte."""
    conteudo = _baixar(fonte.url, fonte.max_bytes)
    if hashlib.sha256(conteudo).hexdigest() != fonte.sha256:
        raise ValueError(f"O SHA-256 da fonte {nome} não corresponde ao valor fixado.")
    return conteudo


def _gravar_fontes(fontes: dict[Path, bytes]) -> None:
    """Prepare todos os arquivos e substitua cada fonte atomicamente."""
    temporarios = {}
    with ExitStack() as limpeza:
        for destino, conteudo in fontes.items():
            pasta = limpeza.enter_context(TemporaryDirectory(dir=destino.parent))
            temporario = Path(pasta) / destino.name
            temporario.write_bytes(conteudo)
            try:
                modo = S_IMODE(destino.stat().st_mode)
            except FileNotFoundError:
                pass
            else:
                temporario.chmod(modo)
            temporarios[destino] = temporario
        for destino, temporario in temporarios.items():
            os.replace(temporario, destino)


def _escrever_ou_comparar(path: Path, esperado: bytes, *, check: bool) -> bool:
    """Grave bytes determinísticos ou confira o arquivo existente."""
    if check:
        if not path.is_file() or path.read_bytes() != esperado:
            logging.error("Artefato desatualizado: %s", path.relative_to(ROOT))
            return False
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(esperado)
    return True


def _artefatos(*, check: bool) -> bool:
    """Compile os índices locais a partir da fonte versionada."""
    fonte = json.loads(FONTE.read_text(encoding="utf-8"))
    dados, documento = compilar(fonte)
    linhas = [
        "",
        "## Achados da validação",
        "",
        "| Código | Severidade | Descrição |",
        "| --- | --- | --- |",
    ]
    linhas.extend(
        f"| `{codigo}` | {severidade} | {descricao} |"
        for codigo, (severidade, descricao) in CODIGOS.items()
    )
    documento = documento.rstrip() + "\n" + "\n".join(linhas) + "\n"
    resultados = (
        (OUT_CODIGOS, _json_bytes(dados)),
        (OUT_DOC, documento.encode("utf-8")),
        (OUT_FERRAMENTAS, _json_bytes(list(FERRAMENTAS))),
    )
    return all(_escrever_ou_comparar(path, conteudo, check=check) for path, conteudo in resultados)


def fonte() -> int:
    """Atualize as fontes versionadas somente após validar todos os downloads."""
    manifesto = _ler_manifesto()
    pacote = _baixar_fonte(manifesto["pacote"], "pacote")
    fontes = {FONTE: _json_bytes(extrair_pacote(pacote))}
    for nome in NOMES:
        naming = json.loads(_baixar_fonte(manifesto[nome], nome))
        if not isinstance(naming, dict) or naming.get("resourceType") != "NamingSystem":
            raise ValueError(f"Fonte NamingSystem inválida: {nome}")
        fontes[NOMES_PATH / f"NamingSystem-{nome}.json"] = _json_bytes(naming)
    _gravar_fontes(fontes)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Execute uma operação de manutenção."""
    parser = argparse.ArgumentParser(description=__doc__)
    comandos = parser.add_subparsers(dest="comando", required=True)
    comandos.add_parser("fonte", help="atualizar as fontes oficiais versionadas")
    artefatos = comandos.add_parser("artefatos", help="gerar os índices offline")
    artefatos.add_argument("--check", action="store_true")
    comandos.add_parser("verificar", help="verificar os padrões e os artefatos")
    args = parser.parse_args(argv)
    try:
        if args.comando == "fonte":
            return fonte()
        if args.comando == "artefatos":
            return 0 if _artefatos(check=args.check) else 1
        _ler_manifesto()
        return verificar_repositorio(
            ROOT,
            IG_VERSION,
            PACOTE_SHA256,
            lambda: _artefatos(check=True) and _verificar_ambientes(),
        )
    except (OSError, ValueError, KeyError, HTTPException) as erro:
        logging.error("%s", erro)
        return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    raise SystemExit(main())
