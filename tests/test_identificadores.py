from __future__ import annotations

import json
from pathlib import Path

import pytest

from rnds import cnes, cns, cpf

_FIXTURAS = Path(__file__).with_name("fixtures")
_CASOS = json.loads((_FIXTURAS / "identificadores.json").read_text(encoding="utf-8"))
CPF_SINTETICO, CPF_SINTETICO_MASCARADO = _CASOS["cpf"]["validos"]
CNS_SINTETICO = _CASOS["cns"]["definitivos"][0]


def conferir(condicao: bool, caso: str) -> None:
    assert condicao, caso


def _soma_dv(base: str, peso: int) -> int:
    return sum(int(digito) * (peso - posicao) for posicao, digito in enumerate(base))


def _referencia_cpf() -> str:
    cpf_base = _CASOS["cpf"]["base"]
    for peso in (10, 11):
        cpf_base += str((_soma_dv(cpf_base, peso) * 10 % 11) % 10)
    return cpf_base


def _referencia_cns_definitivo(base: str) -> str:
    soma = _soma_dv(base, 15)
    sufixos = ("000", "001")
    for sufixo in sufixos:
        dv = -(soma + int(sufixo) * 2) % 11
        if dv != 10:
            return f"{base}{sufixo}{dv}"
    raise AssertionError("Base de CNS definitivo sem dígito decimal")


def test_origem_dos_identificadores_sinteticos() -> None:
    cpf_calculado = _referencia_cpf()
    mascarado = f"{cpf_calculado[:3]}.{cpf_calculado[3:6]}.{cpf_calculado[6:9]}-{cpf_calculado[9:]}"
    conferir(_CASOS["cpf"]["validos"] == [cpf_calculado, mascarado], "CPF com e sem máscara")
    bases_cns = _CASOS["cns"]["bases"]
    definitivos = [_referencia_cns_definitivo(base) for base in bases_cns["definitivos"]]
    conferir(_CASOS["cns"]["definitivos"] == definitivos, "CNS definitivos")
    base = bases_cns["provisorio"]
    provisorio = f"{base}{-_soma_dv(base, 15) % 11}"
    conferir(_CASOS["cns"]["provisorios"] == [provisorio], "CNS provisório")
    for nome, esperados in (
        ("valido.json", [cpf_calculado, definitivos[0]]),
        ("rnds-id-004.json", [cpf_calculado]),
    ):
        bundle = json.loads((_FIXTURAS / "bundles" / nome).read_text(encoding="utf-8"))
        valores = [
            identificador["value"]
            for entrada in bundle["entry"]
            if entrada["resource"]["resourceType"] == "Patient"
            for identificador in entrada["resource"]["identifier"]
        ]
        conferir(valores == esperados, nome)


def test_normalizar_aceita_mascaras_e_ausencia_de_digitos() -> None:
    conferir(cpf.normalizar("123.456.789-00") == "12345678900", "Máscara de CPF")
    conferir(cns.normalizar("012 3456-7890 1234") == "012345678901234", "Máscara de CNS")
    assert cnes.normalizar("12.345-67") == "1234567"
    assert cpf.normalizar(None) is None
    assert cns.normalizar("abc") is None
    assert cnes.normalizar("") is None


def _indices_dv(tipo: str, validos: list[str]) -> list[tuple[int, bool]]:
    return [
        *((indice, True) for indice in range(len(validos))),
        *((indice, False) for indice in range(len(_CASOS[tipo]["invalidos"]))),
    ]


def _ids_dv(tipo: str, validos: list[str]) -> list[str]:
    return [*validos, *(f"invalido-{i}" for i in range(len(_CASOS[tipo]["invalidos"])))]


@pytest.mark.parametrize(
    "indice, esperado",
    _indices_dv("cpf", _CASOS["cpf"]["validos"]),
    ids=_ids_dv("cpf", ["sem-mascara", "com-mascara"]),
)
def test_validacao_cpf(indice: int, esperado: bool) -> None:
    categoria = "validos" if esperado else "invalidos"
    valor = _CASOS["cpf"][categoria][indice]
    conferir(cpf.valido(valor) is esperado, "Validação estrutural de CPF")


@pytest.mark.parametrize(
    "indice, esperado",
    _indices_dv("cns", _CASOS["cns"]["definitivos"] + _CASOS["cns"]["provisorios"]),
    ids=_ids_dv("cns", ["definitivo-prefixo-1", "definitivo-prefixo-2", "provisorio"]),
)
def test_validacao_cns_definitivo_provisorio_e_invalidos(indice: int, esperado: bool) -> None:
    casos = _CASOS["cns"]
    valores = casos["definitivos"] + casos["provisorios"] if esperado else casos["invalidos"]
    valor = valores[indice]
    conferir(cns.valido(valor) is esperado, "Validação estrutural de CNS")


def test_cns_definitivo_com_separador_001() -> None:
    valido = _CASOS["cns"]["definitivos"][1]
    invalido = valido[:11] + "000" + valido[-1]
    conferir(valido[:11] == invalido[:11], "Mesma base de CNS definitivo")
    conferir(valido[11:14] == "001", "Separador válido")
    conferir(invalido[11:14] == "000", "Separador inválido para a base")
    conferir(cns.valido(valido), "CNS definitivo com separador válido")
    conferir(not cns.valido(invalido), "CNS definitivo com separador inválido")


def test_validacao_cnes() -> None:
    for valor in _CASOS["cnes"]["validos"]:
        assert cnes.valido(valor)
    for valor in _CASOS["cnes"]["invalidos"]:
        assert not cnes.valido(valor)


def test_identifica_pessoa_exige_comprimento_e_variedade() -> None:
    for tipo, modulo in (("cpf", cpf), ("cns", cns)):
        for indice, (valor, esperado) in enumerate(_CASOS[tipo]["plausibilidade"]):
            conferir(modulo.identifica_pessoa(valor) is esperado, f"{tipo}: caso {indice}")
            conferir(not modulo.valido(valor), f"{tipo}: plausibilidade sem dígito válido")


def test_quinto_digito_cns_nao_altera_resto_modular() -> None:
    primeiro = _CASOS["cns"]["provisorios"][0]
    segundo = primeiro[:4] + str((int(primeiro[4]) + 1) % 10) + primeiro[5:]
    conferir(primeiro[:4] == segundo[:4], "Parte anterior ao quinto dígito")
    conferir(primeiro[5:] == segundo[5:], "Parte posterior ao quinto dígito")
    conferir(primeiro[4] != segundo[4], "Quintos dígitos distintos")
    conferir(cns.valido(primeiro), "CNS provisório da fixture")
    conferir(cns.valido(segundo), "CNS provisório com quinto dígito alterado")
