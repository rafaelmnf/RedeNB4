"""APs e zonas: o que o sistema sabe de cada AP (nome e zona) e a leitura do aps.yaml.

Uma zona é a área coberta por um AP (pode abranger vários laboratórios).
"""
from dataclasses import dataclass
from pathlib import Path

from .mac import MacInvalido, normalizar_mac


@dataclass(frozen=True, slots=True)
class InfoAp:
    nome: str
    zona: str | None


@dataclass(frozen=True, slots=True)
class ApConfigurado:
    mac: str            # 'AA:BB:CC:DD:EE:FF' (MAC de rede do AP, o do cabeçalho do frame)
    nome: str
    zona: str | None


class ConfigApsInvalida(Exception):
    pass


def ler_config_aps(texto: str) -> list[ApConfigurado]:
    """Valida o conteúdo do aps.yaml:

        aps:
          - mac: "90:4c:81:ce:10:e6"
            nome: AP-NB4-01
            zona: "Zona 1"
    """
    import yaml

    try:
        dados = yaml.safe_load(texto) or {}
    except yaml.YAMLError as exc:
        raise ConfigApsInvalida(f"YAML inválido: {exc}") from None
    itens = dados.get("aps") if isinstance(dados, dict) else None
    if itens is None:
        return []
    if not isinstance(itens, list):
        raise ConfigApsInvalida("'aps' deve ser uma lista")
    aps, vistos = [], set()
    for i, item in enumerate(itens, start=1):
        if not isinstance(item, dict) or "mac" not in item:
            raise ConfigApsInvalida(f"AP nº {i}: informe pelo menos 'mac'")
        try:
            mac = normalizar_mac(str(item["mac"]))
        except MacInvalido:
            raise ConfigApsInvalida(f"AP nº {i}: MAC inválido {item['mac']!r}") from None
        if mac in vistos:
            raise ConfigApsInvalida(f"MAC repetido: {mac}")
        vistos.add(mac)
        nome = str(item.get("nome") or f"AP {mac}").strip()
        zona = item.get("zona")
        zona = str(zona).strip() or None if zona is not None else None
        aps.append(ApConfigurado(mac, nome, zona))
    return aps


def carregar_arquivo_aps(caminho: Path) -> list[ApConfigurado]:
    """Lê o aps.yaml. Arquivo ausente = nenhum AP configurado (todos ficam 'sem zona')."""
    if not caminho.exists():
        return []
    return ler_config_aps(caminho.read_text(encoding="utf-8"))
