"""Simulador de pulseiras Polar: gera frames no formato do AP Aruba e envia pela
mesma porta de ingestão (ws://localhost:8765), passando pelo parser real.

    uv run redenb4 simular --n 5 --cadastrar
    uv run redenb4 simular --n 3 --alto 2 --sumir 3
    uv run redenb4 simular --n 3 --aps 2 --andar 1    # dois APs; a pulseira 1 muda de zona
"""
import asyncio
import random

OUI_POLAR = bytes.fromhex("A09E1A")


# ------------------------------------------------------------ codificação protobuf
def _varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _zigzag(v: int) -> int:
    return (v << 1) ^ (v >> 63)


def campo_varint(numero: int, valor: int) -> bytes:
    return _varint(numero << 3) + _varint(valor)


def campo_bytes(numero: int, valor: bytes) -> bytes:
    return _varint((numero << 3) | 2) + _varint(len(valor)) + valor


def mac_simulado(indice: int) -> bytes:
    return OUI_POLAR + indice.to_bytes(3, "big")


RADIO_AP_SIMULADO = bytes.fromhex("40BD32000001")

# Payload do manufacturer data copiado de uma captura real (Verity Sense); o byte 13
# varia a cada envio e o byte 15 é o BPM.
_PAYLOAD_REAL = bytes.fromhex("7208e53ee003000000007a0101330000")


def advertisement_polar(bpm: int, sequencia: int) -> bytes:
    """Estruturas AD como as da pulseira real: flags, manufacturer data da Polar
    (0x006B, BPM no byte 15) e lista de UUIDs 16 bits (0x180D, 0xFEEE)."""
    payload = bytearray(_PAYLOAD_REAL)
    payload[13] = sequencia & 0xFF          # muda a cada envio, como na pulseira
    payload[15] = bpm & 0xFF
    manuf = b"\xff" + (0x006B).to_bytes(2, "little") + bytes(payload)
    return b"\x02\x01\x06" + bytes([len(manuf)]) + manuf + bytes.fromhex("05020d18eefe")


def entrada_dispositivo(mac: bytes, bpm: int | None, rssi: int, sequencia: int,
                        radio_ap: bytes = RADIO_AP_SIMULADO) -> bytes:
    """Uma entrada no mesmo layout do AP real ([1] MAC, [2] 0, [3] advertisement,
    [4] RSSI sint32, [5] 0, [6] rádio do AP). bpm=None gera só inventário."""
    corpo = campo_bytes(1, mac) + campo_varint(2, 0)
    if bpm is not None:
        corpo += campo_bytes(3, advertisement_polar(bpm, sequencia))
    corpo += campo_varint(4, _zigzag(rssi)) + campo_varint(5, 0) + campo_bytes(6, radio_ap)
    return corpo


MAC_AP_SIMULADO = bytes.fromhex("020000000001")


def montar_frame(entradas: list[bytes], token: str = "", ap_mac: bytes = MAC_AP_SIMULADO,
                 ap_ip: str = "127.0.0.1") -> bytes:
    """Frame no layout do AP real: [1] meta (versão, endpointToken), [2] dados do AP
    (MAC de rede, IP, modelo, firmware) e uma entrada [6] por dispositivo."""
    meta = campo_varint(1, 1) + campo_bytes(2, token.encode()) + campo_varint(3, 3)
    ap = (campo_bytes(1, ap_mac.hex(":").encode()) + campo_bytes(2, ap_mac)
          + campo_bytes(3, ap_ip.encode()) + campo_bytes(5, b"AP-SIM") + campo_bytes(6, b"simulador"))
    cabecalho = campo_bytes(1, meta) + campo_bytes(2, ap)
    return cabecalho + b"".join(campo_bytes(6, e) for e in entradas)


# ------------------------------------------------------------ simulação
PERIODO_ANDAR_S = 60       # --andar: vai de um AP ao outro em 30 s e volta em mais 30 s
NAO_OUVE_DBM = -92         # abaixo disso o AP não ouve a pulseira


class PulseiraSimulada:
    def __init__(self, indice: int, n_aps: int = 1):
        self.indice = indice
        self.mac = mac_simulado(indice)
        self.bpm = random.uniform(65, 85)
        self.rssi = random.uniform(-75, -55)
        self.modo = "normal"                # normal | alto | baixo | sumir | fora
        self.posicao = float((indice - 1) % n_aps)   # perto de qual AP (0, 1, ...)
        self.anda = False

    @property
    def mac_texto(self) -> str:
        return self.mac.hex(":").upper()

    def passo(self) -> tuple[int | None, int]:
        alvo = {"alto": 170, "baixo": 40}.get(self.modo, 75)
        self.bpm += (alvo - self.bpm) * 0.15 + random.gauss(0, 1.5)
        self.rssi = max(-95, min(-40, self.rssi + random.gauss(0, 1.5)))
        bpm = 0 if self.modo == "fora" else round(max(30, min(220, self.bpm)))
        return bpm, round(self.rssi)

    def andar(self, t: float, n_aps: int) -> None:
        """Vai e volta entre o primeiro e o último AP (onda triangular)."""
        if self.anda and n_aps > 1:
            fase = (t % PERIODO_ANDAR_S) / PERIODO_ANDAR_S
            self.posicao = (n_aps - 1) * (2 * fase if fase < 0.5 else 2 * (1 - fase))

    def rssi_no_ap(self, k: int, n_aps: int, rssi_base: int) -> int:
        """Com um AP, o RSSI de sempre; com vários, cai ~30 dB por 'distância' de AP."""
        if n_aps == 1:
            return rssi_base
        return round(-52 - 30 * min(abs(self.posicao - k), 1.5) + random.gauss(0, 2))


async def cadastrar(pulseiras: list[PulseiraSimulada]) -> None:
    """Cadastra os MACs simulados direto no banco (o servidor percebe pelo NOTIFY)."""
    from .config import obter_config
    from .db.repos import pulseiras as repo
    from .db.sessao import criar_engine, criar_fabrica_sessoes

    engine = criar_engine(obter_config().database_url)
    try:
        async with criar_fabrica_sessoes(engine)() as sessao:
            for p in pulseiras:
                try:
                    await repo.cadastrar(sessao, p.mac_texto, f"Simulada {p.indice:02d}")
                    print(f"  + cadastrada {p.mac_texto}")
                except repo.PulseiraDuplicada:
                    await sessao.rollback()
                    print(f"  = {p.mac_texto}: já cadastrada")
    except OSError as exc:
        raise SystemExit(f"Banco indisponível: {exc}") from None
    finally:
        await engine.dispose()


def macs_dos_aps(n: int) -> list[tuple[bytes, str]]:
    """(MAC, descrição) dos APs simulados: os do aps.yaml, na ordem (assim aparecem com as
    zonas de verdade); se faltarem, MACs locais 02:00:00:00:00:0N."""
    from .config import obter_config
    from .dominio.aps import ConfigApsInvalida, carregar_arquivo_aps

    try:
        configurados = carregar_arquivo_aps(obter_config().aps_arquivo)
    except ConfigApsInvalida:
        configurados = []
    aps = []
    for k in range(n):
        if k < len(configurados):
            a = configurados[k]
            aps.append((bytes.fromhex(a.mac.replace(":", "")), f"{a.nome} ({a.zona or 'sem zona'})"))
        else:
            aps.append((bytes.fromhex(f"0200000000{k + 1:02x}"), "fora do aps.yaml (sem zona)"))
    return aps


async def simular(url: str, n: int, intervalo: float, modos: dict[int, str], api: str | None,
                  token: str = "", sumir_apos: float = 0, n_aps: int = 1, andar: list[int] | None = None) -> None:
    """sumir_apos: as pulseiras em modo 'sumir' enviam normalmente por esse tempo (s) e
    depois param, para testar o alerta de sem sinal numa pulseira que já tinha contato.
    n_aps: quantos APs simular (uma conexão por AP; o mesmo advertisement chega por
    todos os APs que ouvem a pulseira). andar: pulseiras que vão e voltam entre os APs."""
    import time

    import websockets

    pulseiras = [PulseiraSimulada(i + 1, n_aps) for i in range(n)]
    for p in pulseiras:
        p.modo = modos.get(p.indice, "normal")
        p.anda = p.indice in (andar or [])
    if api:
        await cadastrar(pulseiras)
    aps = macs_dos_aps(n_aps)
    if n_aps > 1:
        print("APs simulados:")
        for k, (mac, descricao) in enumerate(aps):
            print(f"  {k}  {mac.hex(':')}  {descricao}")
    print("Pulseiras simuladas:")
    for p in pulseiras:
        extra = " (anda entre os APs)" if p.anda else (f" perto do AP {int(p.posicao)}" if n_aps > 1 else "")
        print(f"  {p.indice:2d}  {p.mac_texto}  modo={p.modo}{extra}")

    sequencia = 0
    inicio = time.monotonic()
    while True:
        try:
            conexoes = [await websockets.connect(url, max_size=None) for _ in aps]
            try:
                print(f"Conectado a {url} ({len(conexoes)} AP(s)); enviando a cada {intervalo}s (Ctrl+C para parar)")
                while True:
                    sequencia += 1
                    t = time.monotonic() - inicio
                    por_ap = [[] for _ in aps]
                    for p in pulseiras:
                        bpm, rssi_base = p.passo()
                        p.andar(t, n_aps)
                        if p.modo == "sumir" and t >= sumir_apos:
                            continue
                        for k in range(len(aps)):
                            rssi = p.rssi_no_ap(k, n_aps, rssi_base)
                            if rssi >= NAO_OUVE_DBM:
                                por_ap[k].append(entrada_dispositivo(p.mac, bpm, rssi, sequencia))
                    for k, (ws, (mac_ap, _)) in enumerate(zip(conexoes, aps, strict=True)):
                        # um dispositivo qualquer só de inventário, como o AP real manda
                        entradas = por_ap[k] + [entrada_dispositivo(bytes.fromhex("112233445566"), None, -80,
                                                                    sequencia)]
                        await ws.send(montar_frame(entradas, token, ap_mac=mac_ap, ap_ip=f"127.0.0.{k + 1}"))
                    await asyncio.sleep(intervalo)
            finally:
                for ws in conexoes:
                    await ws.close()
        except (OSError, websockets.exceptions.WebSocketException) as exc:
            print(f"Sem conexão com {url} ({exc}); tentando de novo em 3 s")
            await asyncio.sleep(3)


def executar(args) -> None:
    modos = {}
    for modo in ("alto", "baixo", "sumir", "fora"):
        for indice in getattr(args, modo) or []:
            modos[indice] = modo
    api = args.api if args.cadastrar else None
    try:
        asyncio.run(simular(args.url, args.n, args.intervalo, modos, api, args.token, args.sumir_apos,
                            args.aps, args.andar))
    except KeyboardInterrupt:
        print("\nSimulador encerrado.")
