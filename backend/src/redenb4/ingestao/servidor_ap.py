"""Servidor WebSocket que recebe a telemetria BLE do AP Aruba.

O AP é o cliente: conecta em ws://<servidor>:PORTA_AP e envia frames protobuf
binários. O servidor nunca envia comandos ao AP; ele só filtra pela allowlist.
"""
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

import websockets
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..db.repos.aps import garantir_ap, registrar_radio
from ..dominio.aps import InfoAp
from ..dominio.leitura import Leitura
from ..dominio.mac import bytes_para_mac
from . import aruba_parser
from .allowlist import Allowlist

log = logging.getLogger(__name__)
MAX_DUMPS = 3
VARREDURA_DESCONHECIDAS_S = 10     # procura Polar não cadastradas no máximo a cada 10 s
AVISO_DESCONHECIDA_S = 300         # repete o aviso de cada MAC não cadastrado a cada 5 min


class ServidorAP:
    def __init__(self, allowlist: Allowlist, processar, fabrica_sessoes: async_sessionmaker[AsyncSession],
                 dump: bool = False, arquivo_raw: Path | None = None, token: str = "", ao_novo_ap=None,
                 aps: dict[int, InfoAp] | None = None):
        """processar: função que recebe list[Leitura] (o pipeline).
        token: endpointToken esperado no cabeçalho de cada frame (vazio = não valida).
        ao_novo_ap: callback(ap_id, InfoAp) chamado quando um AP é visto pela primeira vez.
        aps: ap_id -> InfoAp já conhecidos (nome e zona, do aps.yaml), para os logs."""
        self.token = token
        self._ao_novo_ap = ao_novo_ap
        self.allowlist = allowlist
        self.processar = processar
        self._fabrica = fabrica_sessoes
        self.dump = dump
        self.arquivo_raw = arquivo_raw
        self._dumps_feitos = 0
        self._cabecalhos_mostrados: set[str] = set()     # --dump: um cabeçalho por AP
        self.conexoes = 0
        # Polar vistas pelo AP mas não cadastradas: mac -> (horário, rssi). Útil para cadastrar.
        self.nao_cadastradas: dict[str, tuple[datetime, int | None]] = {}
        self._ultima_varredura = 0.0
        self._ultimo_aviso: dict[str, float] = {}
        # MAC de rede do AP (cabeçalho do frame) -> aps.id. É o MAC do aps.yaml.
        self._aps: dict[str, int] = {}
        self._info_aps = aps if aps is not None else {}
        self._radios_gravados: set[tuple[int, str]] = set()
        self._avisou_sem_ap = False

    def descrever_ap(self, ap_id: int | None) -> str:
        info = self._info_aps.get(ap_id)
        if info is None:
            return f"AP {ap_id}"
        return f"{info.nome} ({info.zona or 'sem zona'})"

    async def _ap_id(self, mac_ap: str | None) -> int | None:
        """aps.id do AP que enviou o frame, pelo MAC do cabeçalho; cria a linha (sem zona)
        se o AP não estiver no aps.yaml."""
        if mac_ap is None:
            if not self._avisou_sem_ap:
                self._avisou_sem_ap = True
                log.warning("Frame sem a identificação do AP (cabeçalho [2]); leituras ficam sem zona")
            return None
        if mac_ap in self._aps:
            return self._aps[mac_ap]
        try:
            async with self._fabrica() as sessao:
                ap = await garantir_ap(sessao, mac_ap)
        except Exception:
            log.exception("Não foi possível registrar o AP %s", mac_ap)
            return None
        self._aps[mac_ap] = ap.id
        if ap.id not in self._info_aps or ap.zona is None:
            log.warning("AP %s não está no aps.yaml: as pulseiras que ele ouvir ficam 'sem zona'. "
                        "Inclua-o no aps.yaml e reinicie o servidor.", mac_ap)
        if self._ao_novo_ap is not None:
            self._ao_novo_ap(ap.id, InfoAp(ap.nome, ap.zona))
        return ap.id

    async def _gravar_radio(self, ap_id: int | None, radio: str | None) -> None:
        if ap_id is None or radio is None or (ap_id, radio) in self._radios_gravados:
            return
        self._radios_gravados.add((ap_id, radio))
        try:
            async with self._fabrica() as sessao:
                await registrar_radio(sessao, ap_id, radio)
        except Exception:
            log.exception("Não foi possível gravar o rádio BLE do AP %s", ap_id)

    async def processar_frame(self, frame: bytes, agora: datetime | None = None) -> list[Leitura]:
        """Decodifica um frame e entrega as leituras ao pipeline. Separado do handler para teste."""
        agora = agora or datetime.now(UTC)
        macs = self.allowlist.macs
        info = aruba_parser.extrair_ap(frame)
        mac_ap = bytes_para_mac(info.mac) if info else None
        if self.dump and mac_ap not in self._cabecalhos_mostrados:
            self._cabecalhos_mostrados.add(mac_ap)
            print(f"\n===== CABEÇALHO DO PRIMEIRO FRAME DO AP {mac_ap} ({info.ip if info else '?'}) =====")
            for linha in aruba_parser.resumir_frame(frame):
                print("  " + linha)
            print("=======================================\n", flush=True)
        self._procurar_nao_cadastradas(frame, macs, agora)
        if self.dump and self._dumps_feitos < MAX_DUMPS:
            for _, no in aruba_parser.achar_nos_com_macs(frame, macs):
                if aruba_parser.extrair_bpm(no)[0] is not None and self._dumps_feitos < MAX_DUMPS:
                    self._dumps_feitos += 1
                    print("\n===== ENTRADA COM ADVERTISEMENT =====")
                    aruba_parser.mostrar_no(no, macs)
                    print("=====================================\n")
        ap_id = await self._ap_id(mac_ap)
        leituras = []
        for a in aruba_parser.decodificar_frame(frame, macs):
            radio = bytes_para_mac(a.radio_ap) if a.radio_ap else None
            await self._gravar_radio(ap_id, radio)
            leituras.append(Leitura(bytes_para_mac(a.mac), a.bpm, a.rssi, agora, a.payload, ap_id, radio))
        if leituras:
            self.processar(leituras)
        return leituras

    def _procurar_nao_cadastradas(self, frame: bytes, macs: frozenset[bytes], agora: datetime) -> None:
        relogio = time.monotonic()
        if relogio - self._ultima_varredura < VARREDURA_DESCONHECIDAS_S:
            return
        self._ultima_varredura = relogio
        for mac_b, rssi in aruba_parser.achar_polar_no_frame(frame).items():
            if mac_b in macs:
                continue
            mac = bytes_para_mac(mac_b)
            self.nao_cadastradas[mac] = (agora, rssi)
            if relogio - self._ultimo_aviso.get(mac, -AVISO_DESCONHECIDA_S) >= AVISO_DESCONHECIDA_S:
                self._ultimo_aviso[mac] = relogio
                log.warning("Pulseira Polar NÃO cadastrada detectada: %s (RSSI %s dBm). "
                            "Cadastre em /pulseiras para aceitar os dados dela.", mac, rssi)

    def token_valido(self, frame: bytes) -> bool:
        return not self.token or aruba_parser.extrair_token(frame) == self.token

    async def handler(self, websocket) -> None:
        peer = websocket.remote_address[0] if websocket.remote_address else "desconhecido"
        log.info("AP conectado: %s", peer)
        if self.dump:
            self._mostrar_requisicao(websocket)
        self.conexoes += 1
        identificado = False
        try:
            async for msg in websocket:
                if not isinstance(msg, bytes):
                    continue
                if not self.token_valido(msg):
                    log.warning("Frame de %s com endpointToken inválido ou ausente; conexão recusada. "
                                "Confira TOKEN_AP no .env e o endpointToken no AP.", peer)
                    await websocket.close(1008, "token invalido")
                    break
                if self.arquivo_raw is not None:
                    with self.arquivo_raw.open("ab") as f:
                        f.write(len(msg).to_bytes(4, "big") + msg)
                if not identificado:
                    identificado = True
                    info = aruba_parser.extrair_ap(msg)
                    if info is not None:
                        ap_id = await self._ap_id(bytes_para_mac(info.mac))
                        log.info("AP %s em %s identificado: %s", bytes_para_mac(info.mac), peer,
                                 self.descrever_ap(ap_id))
                try:
                    await self.processar_frame(msg)
                except Exception:
                    log.exception("Erro ao processar frame do AP %s", peer)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self.conexoes -= 1
            log.info("AP desconectado: %s", peer)

    @staticmethod
    def _mostrar_requisicao(websocket) -> None:
        """--dump: mostra o caminho e os cabeçalhos do handshake do AP, para descobrir
        como o endpointToken é enviado. Valores de cabeçalhos sensíveis saem mascarados."""
        req = getattr(websocket, "request", None)
        if req is None:
            return
        print(f"\n===== HANDSHAKE DO AP: path={req.path} =====")
        for nome, valor in req.headers.raw_items():
            if nome.lower() in ("authorization", "cookie", "x-auth-token", "token"):
                valor = f"{valor[:10]}… ({len(valor)} caracteres)"
            print(f"  {nome}: {valor}")
        print("=============================================\n")

    def servir(self, host: str, porta: int):
        """Devolve o servidor (use com 'async with' ou guarde para fechar depois)."""
        return websockets.serve(self.handler, host, porta, max_size=None)
