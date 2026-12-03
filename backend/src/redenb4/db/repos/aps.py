"""APs: identificados pelo MAC de rede (cabeçalho do frame); nome e zona vêm do aps.yaml."""
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ...dominio.aps import ApConfigurado, InfoAp
from ..models import Ap


async def garantir_ap(sessao: AsyncSession, identificador: str) -> Ap:
    """Devolve o AP com esse identificador, criando-o (sem zona) na primeira conexão."""
    await sessao.execute(
        insert(Ap)
        .values(nome=f"AP {identificador}", identificador=identificador)
        .on_conflict_do_nothing(index_elements=[Ap.identificador])
    )
    await sessao.commit()
    return await sessao.scalar(select(Ap).where(Ap.identificador == identificador))


async def sincronizar_com_arquivo(sessao: AsyncSession, aps: list[ApConfigurado]) -> None:
    """Grava os APs do aps.yaml (o arquivo manda: sobrescreve nome e zona)."""
    for a in aps:
        await sessao.execute(
            insert(Ap)
            .values(identificador=a.mac, nome=a.nome, zona=a.zona)
            .on_conflict_do_update(index_elements=[Ap.identificador], set_={"nome": a.nome, "zona": a.zona})
        )
    await sessao.commit()


async def registrar_radio(sessao: AsyncSession, ap_id: int, radio: str) -> None:
    ap = await sessao.get(Ap, ap_id)
    if ap is not None and ap.radio_ble != radio:
        ap.radio_ble = radio
        await sessao.commit()


async def listar(sessao: AsyncSession) -> dict[int, InfoAp]:
    """ap_id -> (nome, zona), para mostrar a zona de cada pulseira."""
    return {a.id: InfoAp(a.nome, a.zona) for a in (await sessao.scalars(select(Ap))).all()}
