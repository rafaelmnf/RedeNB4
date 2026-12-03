"""Vários APs: identidade pelo MAC do cabeçalho, aps.yaml, zona e leituras sem duplicatas."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from redenb4.config import Config
from redenb4.db.models import Ap
from redenb4.db.repos import aps as repo_aps
from redenb4.db.repos import pulseiras as repo_puls
from redenb4.dominio.aps import ConfigApsInvalida, InfoAp, ler_config_aps
from redenb4.dominio.leitura import Leitura
from redenb4.dominio.mac import bytes_para_mac
from redenb4.ingestao.allowlist import Allowlist
from redenb4.ingestao.servidor_ap import ServidorAP
from redenb4.servicos.pipeline import Pipeline
from redenb4.simulador import RADIO_AP_SIMULADO, entrada_dispositivo, mac_simulado, montar_frame

YAML = """
aps:
  - mac: "90:4c:81:ce:10:e6"
    nome: AP-NB4-01
    zona: "Zona 1"
  - mac: "90-4C-81-CE-52-EE"
    nome: AP-NB4-02
    zona: "Zona 2"
"""
MAC_AP1, MAC_AP2 = "90:4C:81:CE:10:E6", "90:4C:81:CE:52:EE"


def test_le_o_aps_yaml():
    aps = ler_config_aps(YAML)
    assert [(a.mac, a.nome, a.zona) for a in aps] == [(MAC_AP1, "AP-NB4-01", "Zona 1"),
                                                      (MAC_AP2, "AP-NB4-02", "Zona 2")]
    assert ler_config_aps("") == []


@pytest.mark.parametrize("texto, erro", [
    ("aps: [{mac: 'xx'}]", "MAC inválido"),
    ("aps: [{mac: '90:4c:81:ce:10:e6'}, {mac: '90:4C:81:CE:10:E6'}]", "repetido"),
    ("aps: {mac: 1}", "lista"),
    ("aps: [{nome: sem-mac}]", "mac"),
    ("aps: [", "YAML inválido"),
])
def test_aps_yaml_invalido(texto, erro):
    with pytest.raises(ConfigApsInvalida, match=erro):
        ler_config_aps(texto)


async def test_sincroniza_aps_do_arquivo(fabrica):
    async with fabrica() as s:
        await repo_aps.sincronizar_com_arquivo(s, ler_config_aps(YAML))
        await repo_aps.sincronizar_com_arquivo(s, ler_config_aps(YAML.replace("Zona 2", "Área B")))
        aps = await repo_aps.listar(s)
    assert sorted(aps.values(), key=lambda a: a.nome) == [InfoAp("AP-NB4-01", "Zona 1"),
                                                           InfoAp("AP-NB4-02", "Área B")]


async def test_frame_identifica_o_ap_pelo_cabecalho(fabrica):
    mac = mac_simulado(1)
    async with fabrica() as s:
        await repo_puls.cadastrar(s, bytes_para_mac(mac), None)
        await repo_aps.sincronizar_com_arquivo(s, ler_config_aps(YAML))
        aps = await repo_aps.listar(s)
    al = Allowlist(fabrica)
    await al.recarregar()
    recebidas = []
    servidor = ServidorAP(al, recebidas.extend, fabrica, aps=aps)

    ap2 = bytes.fromhex(MAC_AP2.replace(":", ""))
    await servidor.processar_frame(montar_frame([entrada_dispositivo(mac, 75, -60, 1)], ap_mac=ap2))
    desconhecido = bytes.fromhex("020000000009")
    await servidor.processar_frame(montar_frame([entrada_dispositivo(mac, 76, -61, 2)], ap_mac=desconhecido))

    async with fabrica() as s:
        linhas = {a.identificador: a for a in (await s.scalars(select(Ap))).all()}
    assert linhas[MAC_AP2].radio_ble == bytes_para_mac(RADIO_AP_SIMULADO)      # rádio guardado
    assert linhas["02:00:00:00:00:09"].zona is None                            # fora do aps.yaml
    assert [x.ap_id for x in recebidas] == [linhas[MAC_AP2].id, linhas["02:00:00:00:00:09"].id]


async def test_pipeline_dois_aps_grava_uma_vez_e_muda_de_zona(fabrica):
    mac = "A0:9E:1A:00:00:01"
    async with fabrica() as s:
        await repo_puls.cadastrar(s, mac, "Pulseira 01")
    al = Allowlist(fabrica)
    await al.recarregar()

    class Gravador:
        def __init__(self):
            self.linhas = []

        def adicionar(self, *linha):
            self.linhas.append(linha)

    gravador = Gravador()
    pipeline = Pipeline(al, gravador, Config(zona_histerese_db=6, zona_confirmacao_s=4, zona_perda_s=6))
    pipeline.aps.update({1: InfoAp("AP-NB4-01", "Zona 1"), 2: InfoAp("AP-NB4-02", "Zona 2")})
    eventos = []
    pipeline.ao_evento(lambda tipo, st: eventos.append((tipo, st.ap_id)))
    t0 = datetime.now(UTC)

    def advertisement(seg, rssi1, rssi2):     # o mesmo advertisement ouvido pelos dois APs
        ts = t0 + timedelta(seconds=seg)
        payload = bytes([seg])
        pipeline.processar([Leitura(mac, 80, rssi1, ts, payload, 1)])
        pipeline.processar([Leitura(mac, 80, rssi2, ts, payload, 2)])

    for seg in range(10):
        advertisement(seg, -55, -85)                 # perto do AP1
    for seg in range(10, 30):
        advertisement(seg, -85, -50)                 # andou para perto do AP2
    assert len(gravador.linhas) == 30                # uma linha por advertisement, nunca duas
    aps_gravados = [linha[4] for linha in gravador.linhas]
    assert aps_gravados[:10] == [1] * 10 and aps_gravados[-5:] == [2] * 5
    assert ("status", 2) in eventos                  # mudança de zona avisada ao site
    assert pipeline.status[1].ap_id == 2 and pipeline.zona(2) == "Zona 2"
