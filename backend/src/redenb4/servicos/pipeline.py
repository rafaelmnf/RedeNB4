"""Pipeline de processamento: leitura → seletor (AP mais próximo, sem duplicatas) →
status em memória → gravação.

Cada estágio é independente: os alertas e o envio ao navegador entram como ouvintes
(`ao_evento`) sem reescrever a ingestão.
"""
import logging
from dataclasses import dataclass
from datetime import datetime

from ..config import Config
from ..dominio.aps import InfoAp
from ..dominio.leitura import Leitura
from ..dominio.seletor import ConfigZona, MudancaZona, Seletor
from ..dominio.sinal import SuavizadorRssi, estimar_distancia
from ..ingestao.allowlist import Allowlist
from .gravador import GravadorLote

log = logging.getLogger(__name__)


@dataclass
class StatusPulseira:
    pulseira_id: int
    mac: str
    nome: str
    pesquisador: str | None = None      # quem está usando (vínculo ativo)
    atribuicao_id: int | None = None
    ultimo_contato: datetime | None = None
    ultimo_bpm: int | None = None
    ultima_leitura: datetime | None = None
    rssi: float | None = None
    distancia_m: float | None = None
    ap_id: int | None = None
    fora_do_braco: bool = False
    bateria: int | None = None          # não vem no advertisement; reservado

    def esta_online(self, agora: datetime, limite_s: float) -> bool:
        """Teve contato (qualquer advertisement) nos últimos `limite_s` segundos."""
        return self.ultimo_contato is not None and (agora - self.ultimo_contato).total_seconds() <= limite_s


@dataclass
class Pipeline:
    allowlist: Allowlist
    gravador: GravadorLote
    config: Config
    seletor: Seletor | None = None

    def __post_init__(self):
        if self.seletor is None:
            c = self.config
            self.seletor = Seletor(ConfigZona(c.zona_histerese_db, c.zona_confirmacao_s, c.zona_perda_s,
                                              c.alpha_rssi))
        self.status: dict[int, StatusPulseira] = {}
        self._ultimo_payload: dict[int, bytes] = {}
        self._rssi = SuavizadorRssi(self.config.alpha_rssi)
        self._ouvintes = []
        self.aps: dict[int, InfoAp] = {}         # aps.id -> nome e zona, para exibir no site

    def zona(self, ap_id: int | None) -> str:
        info = self.aps.get(ap_id)
        return info.zona if info and info.zona else "sem zona"

    def ao_evento(self, callback) -> None:
        """callback(tipo: str, dados: dict) recebe eventos (ex.: 'leitura')."""
        self._ouvintes.append(callback)

    def _emitir(self, tipo: str, dados) -> None:
        for cb in self._ouvintes:
            try:
                cb(tipo, dados)
            except Exception:
                log.exception("Erro num ouvinte do pipeline")

    def processar(self, leituras: list[Leitura]) -> None:
        for leitura in self.seletor.selecionar(leituras):
            pulseira = self.allowlist.obter(bytes.fromhex(leitura.mac.replace(":", "")))
            if pulseira is None:
                continue                                  # desativada entre o parse e aqui
            st = self.status.get(pulseira.pulseira_id)
            if st is None:
                st = self.status[pulseira.pulseira_id] = StatusPulseira(
                    pulseira.pulseira_id, pulseira.mac, pulseira.nome
                )
            st.nome = pulseira.nome
            st.pesquisador = pulseira.pesquisador
            st.atribuicao_id = pulseira.atribuicao_id

            # Todo advertisement conta como contato, mesmo repetido.
            st.ultimo_contato = leitura.ts
            st.ap_id = leitura.ap_id
            st.rssi = self._rssi.suavizar(f"{pulseira.mac}@{leitura.ap_id}", leitura.rssi)   # RSSI do AP dono
            st.distancia_m = estimar_distancia(st.rssi, self.config.tx_power, self.config.fator_ambiente)
            st.fora_do_braco = leitura.fora_do_braco

            if leitura.payload == self._ultimo_payload.get(pulseira.pulseira_id):
                continue                                  # mesmo advertisement repetido
            self._ultimo_payload[pulseira.pulseira_id] = leitura.payload

            if leitura.fora_do_braco:
                log.info("%s (%s) fora do braço (BPM 0)", st.nome, st.mac)
                self._emitir("status", st)
                continue

            st.ultimo_bpm = leitura.bpm
            st.ultima_leitura = leitura.ts
            self.gravador.adicionar(leitura.ts, pulseira.pulseira_id, leitura.bpm, leitura.rssi,
                                    leitura.ap_id, pulseira.atribuicao_id)
            log.info("%s (%s) [%s] %s | %3d BPM | RSSI %s dBm | ~%s m",
                     st.nome, st.mac, st.pesquisador or "não vinculada", self.zona(leitura.ap_id), leitura.bpm,
                     st.rssi, st.distancia_m)
            self._emitir("leitura", st)
        for mudanca in self.seletor.tirar_mudancas():
            self._mudou_de_zona(mudanca)

    def _mudou_de_zona(self, m: MudancaZona) -> None:
        pulseira = self.allowlist.obter(bytes.fromhex(m.mac.replace(":", "")))
        st = self.status.get(pulseira.pulseira_id) if pulseira else None
        if st is None:
            return
        st.ap_id = m.para
        if m.de is None:
            return                                        # primeira vez que é vista: não é mudança
        log.info("%s (%s) [%s] mudou de zona: %s → %s", st.nome, st.mac, st.pesquisador or "não vinculada",
                 self.zona(m.de), self.zona(m.para))
        self._emitir("status", st)

    def esquecer_removidas(self) -> None:
        """Chamado após recarga da allowlist: tira do status as pulseiras que saíram."""
        aceitas = {p.pulseira_id: p for p in map(self.allowlist.obter, self.allowlist.macs)}
        for pid, st in self.status.items():
            if pid in aceitas:   # vínculo pode ter mudado: reflete já, sem esperar a próxima leitura
                st.pesquisador = aceitas[pid].pesquisador
                st.atribuicao_id = aceitas[pid].atribuicao_id
        validos = aceitas.keys()
        for pid in list(self.status):
            if pid not in validos:
                self.seletor.esquecer(self.status[pid].mac)
                del self.status[pid]
                self._ultimo_payload.pop(pid, None)
