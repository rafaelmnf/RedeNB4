"""Seleção do AP mais próximo (zona) e descarte das leituras duplicadas.

Com dois APs, o mesmo advertisement de uma pulseira chega duas vezes, uma por AP.
Cada pulseira tem um AP "dono" (a zona onde ela está). Só as leituras do dono seguem
para o pipeline; as dos outros APs servem apenas para medir o sinal deles.

Troca de dono (= mudança de zona):
- sem dono ainda → o primeiro AP que ouvir; nos primeiros `confirmacao_s` segundos, se
  outro AP ouvir bem melhor (acima da histerese), ele assume na hora, sem contar como
  mudança de zona (a pulseira acabou de aparecer);
- o dono não ouve a pulseira há mais de `perda_s` → o AP com melhor RSSI entre os que
  a ouviram nesse intervalo;
- outro AP com RSSI suavizado maior que o do dono + `histerese_db`, sem parar, por
  `confirmacao_s` → ele vira o dono.
A histerese e a confirmação evitam que a zona fique pulando na fronteira entre APs.
Com um AP só, todas as leituras passam (o comportamento de antes).
"""
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from .leitura import Leitura


@dataclass(frozen=True, slots=True)
class ConfigZona:
    histerese_db: float = 6.0
    confirmacao_s: float = 4.0
    perda_s: float = 6.0
    alpha: float = 0.25           # suavização (EMA) do RSSI de cada AP


@dataclass(frozen=True, slots=True)
class MudancaZona:
    mac: str                      # pulseira
    de: int | None                # ap_id anterior (None = primeira vez)
    para: int | None
    ts: datetime


_SEM_DONO = object()      # ainda não escolhido (None é um ap_id válido: AP desconhecido)


@dataclass
class _Pulseira:
    dono: object = _SEM_DONO
    rssi: dict = field(default_factory=dict)          # ap_id -> RSSI suavizado
    visto: dict = field(default_factory=dict)         # ap_id -> último horário em que ouviu
    candidato: tuple | None = None                    # (ap_id, desde) melhor que o dono
    ultimo_payload: bytes | None = None               # último advertisement aceito
    desde: datetime | None = None                     # quando foi vista pela primeira vez


class Seletor:
    def __init__(self, config: ConfigZona | None = None):
        self.config = config or ConfigZona()
        self._pulseiras: dict[str, _Pulseira] = {}
        self._mudancas: list[MudancaZona] = []

    def dono(self, mac: str) -> int | None:
        p = self._pulseiras.get(mac)
        return None if p is None or p.dono is _SEM_DONO else p.dono

    def tirar_mudancas(self) -> list[MudancaZona]:
        """Mudanças de zona desde a última chamada."""
        m, self._mudancas = self._mudancas, []
        return m

    def esquecer(self, mac: str) -> None:
        self._pulseiras.pop(mac, None)

    def _trocar(self, mac: str, p: _Pulseira, para: int | None, ts: datetime, inicial: bool = False) -> None:
        de = None if inicial or p.dono is _SEM_DONO else p.dono
        self._mudancas.append(MudancaZona(mac, de, para, ts))
        p.dono = para
        p.candidato = None

    def _atualizar_rssi(self, p: _Pulseira, ap: int | None, rssi: int | None) -> None:
        if rssi is None:
            return
        anterior = p.rssi.get(ap)
        a = self.config.alpha
        p.rssi[ap] = float(rssi) if anterior is None else anterior + a * (rssi - anterior)

    def selecionar(self, leituras: Iterable[Leitura]) -> list[Leitura]:
        cfg = self.config
        aceitas = []
        for leitura in leituras:
            mac, ap, ts = leitura.mac, leitura.ap_id, leitura.ts
            p = self._pulseiras.setdefault(mac, _Pulseira())
            self._atualizar_rssi(p, ap, leitura.rssi)
            p.visto[ap] = ts

            if p.dono is _SEM_DONO:
                p.desde = ts
                self._trocar(mac, p, ap, ts)                       # primeira vez
            elif ap != p.dono:
                visto_dono = p.visto.get(p.dono)
                if visto_dono is None or (ts - visto_dono).total_seconds() > cfg.perda_s:
                    # o dono perdeu a pulseira: fica com o melhor AP que ainda ouve
                    recentes = [a for a, t in p.visto.items() if (ts - t).total_seconds() <= cfg.perda_s]
                    melhor = max(recentes, key=lambda a: p.rssi.get(a, float("-inf")))
                    self._trocar(mac, p, melhor, ts)
                else:
                    melhor_que_dono = (p.rssi.get(ap, float("-inf"))
                                       > p.rssi.get(p.dono, float("-inf")) + cfg.histerese_db)
                    inicio = (ts - p.desde).total_seconds() <= cfg.confirmacao_s
                    if not melhor_que_dono:
                        if p.candidato and p.candidato[0] == ap:
                            p.candidato = None
                    elif inicio:
                        self._trocar(mac, p, ap, ts, inicial=True)  # acabou de aparecer: decide já
                    elif p.candidato is None or p.candidato[0] != ap:
                        p.candidato = (ap, ts)
                    elif (ts - p.candidato[1]).total_seconds() >= cfg.confirmacao_s:
                        self._trocar(mac, p, ap, ts)
            elif p.candidato is not None:
                # leitura do dono: o candidato ainda é bem melhor? senão, desiste dele
                cand = p.candidato[0]
                if p.rssi.get(cand, float("-inf")) <= p.rssi.get(ap, float("-inf")) + cfg.histerese_db:
                    p.candidato = None

            # Só o dono passa. Na troca de dono, o mesmo advertisement pode já ter passado
            # pelo dono anterior no mesmo instante: o payload igual evita essa duplicata.
            if ap == p.dono and leitura.payload != p.ultimo_payload:
                p.ultimo_payload = leitura.payload
                aceitas.append(leitura)
        return aceitas
