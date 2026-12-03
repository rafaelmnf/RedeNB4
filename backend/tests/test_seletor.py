"""Seletor do AP mais próximo: um dono por pulseira, sem duplicatas, sem ficar pulando."""
from datetime import UTC, datetime, timedelta

from redenb4.dominio.leitura import Leitura
from redenb4.dominio.seletor import ConfigZona, MudancaZona, Seletor

T0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
MAC = "A0:9E:1A:00:00:01"
AP1, AP2 = 1, 2
CFG = ConfigZona(histerese_db=6, confirmacao_s=4, perda_s=6, alpha=1.0)   # alpha 1 = sem suavizar (testes claros)


def L(seg: float, ap: int, rssi: int, mac: str = MAC) -> Leitura:
    return Leitura(mac, 75, rssi, T0 + timedelta(seconds=seg), bytes([int(seg) % 256]), ap)


def passar(s: Seletor, *leituras):
    return [(x.ap_id, x.ts) for x in s.selecionar(leituras)]


def test_mesmo_advertisement_repetido_passa_uma_vez():
    s = Seletor(CFG)
    assert len(s.selecionar([L(0, AP1, -60), L(0, AP1, -60)])) == 1


def test_um_ap_so_passa_tudo():
    s = Seletor(CFG)
    assert len(s.selecionar([L(i, AP1, -60) for i in range(5)])) == 5
    assert s.tirar_mudancas() == [MudancaZona(MAC, None, AP1, T0)]
    assert s.tirar_mudancas() == []


def test_dois_aps_ouvindo_so_o_dono_passa():
    s = Seletor(CFG)
    aceitas = []
    for i in range(10):          # cada advertisement chega pelos dois APs
        aceitas += s.selecionar([L(i, AP1, -55), L(i, AP2, -80)])
    assert len(aceitas) == 10 and {x.ap_id for x in aceitas} == {AP1}
    assert s.dono(MAC) == AP1


def test_melhor_por_pouco_nao_troca():
    s = Seletor(CFG)
    s.selecionar([L(0, AP1, -60)])
    for i in range(1, 20):                                      # inclusive na janela inicial
        s.selecionar([L(i, AP1, -60), L(i, AP2, -56)])          # 4 dB melhor < histerese de 6
    assert s.dono(MAC) == AP1


def _dono_estabelecido(s: Seletor, ap: int = AP1) -> None:
    """Passa da janela inicial (confirmacao_s) com um dono definido."""
    for i in range(6):
        s.selecionar([L(i, ap, -60)])
    s.tirar_mudancas()


def test_troca_so_depois_da_confirmacao():
    s = Seletor(CFG)
    _dono_estabelecido(s)
    for i in range(10, 13):                                     # 3 s melhor: ainda não
        s.selecionar([L(i, AP1, -75), L(i, AP2, -55)])
    assert s.dono(MAC) == AP1
    aceitas = s.selecionar([L(14, AP1, -75), L(14, AP2, -55)])  # 4 s seguidos (desde t=10)
    assert s.dono(MAC) == AP2
    # o advertisement de t=14 passou pelo AP1 (ainda dono); a cópia do AP2 é descartada
    assert [x.ap_id for x in aceitas] == [AP1]
    assert passar(s, L(15, AP1, -75), L(15, AP2, -55)) == [(AP2, T0 + timedelta(seconds=15))]
    assert s.tirar_mudancas() == [MudancaZona(MAC, AP1, AP2, T0 + timedelta(seconds=14))]


def test_ao_aparecer_vai_direto_para_o_ap_bem_melhor():
    """O AP mais distante pode mandar o frame primeiro; nos primeiros segundos o mais
    próximo assume na hora, sem esperar a confirmação e sem contar como mudança."""
    s = Seletor(CFG)
    assert passar(s, L(0, AP2, -82)) == [(AP2, T0)]
    assert passar(s, L(0, AP1, -55)) == []          # mesmo advertisement: a cópia do AP1 não passa
    assert s.dono(MAC) == AP1                       # mas o AP1 já assumiu
    assert passar(s, L(1, AP1, -55), L(1, AP2, -82)) == [(AP1, T0 + timedelta(seconds=1))]
    assert [m.de for m in s.tirar_mudancas()] == [None, None]     # nenhuma "mudança de zona"


def test_dono_some_troca_para_quem_ainda_ouve():
    s = Seletor(CFG)
    s.selecionar([L(0, AP1, -60), L(0, AP2, -85)])
    assert s.dono(MAC) == AP1
    assert passar(s, L(4, AP2, -85)) == []                      # o AP1 ainda está dentro do prazo
    assert passar(s, L(7, AP2, -85)) == [(AP2, T0 + timedelta(seconds=7))]   # AP1 sumiu há 7 s > 6 s
    assert s.dono(MAC) == AP2


def test_fronteira_oscilando_nao_fica_trocando():
    s = Seletor(CFG)
    _dono_estabelecido(s)
    for i in range(10, 70):
        # o AP2 fica bem melhor por 2 s e depois volta a empatar, repetidamente
        rssi2 = -50 if i % 4 in (1, 2) else -60
        s.selecionar([L(i, AP1, -60), L(i, AP2, rssi2)])
    assert s.dono(MAC) == AP1 and s.tirar_mudancas() == []


def test_pulseiras_independentes():
    s = Seletor(CFG)
    outra = "A0:9E:1A:00:00:02"
    aceitas = s.selecionar([L(0, AP1, -55), L(0, AP2, -85), L(0, AP2, -50, outra), L(0, AP1, -85, outra)])
    assert {(x.mac, x.ap_id) for x in aceitas} == {(MAC, AP1), (outra, AP2)}


def test_suavizacao_segura_pico_isolado():
    s = Seletor(ConfigZona(histerese_db=6, confirmacao_s=4, perda_s=6, alpha=0.25))
    s.selecionar([L(0, AP1, -60), L(0, AP2, -70)])
    for i in range(1, 6):
        rssi2 = -40 if i == 3 else -70          # um pico de um único advertisement
        s.selecionar([L(i, AP1, -60), L(i, AP2, rssi2)])
    assert s.dono(MAC) == AP1
