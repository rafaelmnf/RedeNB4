import { Alert, Badge, Group, Loader, SegmentedControl, SimpleGrid, Text, Title } from "@mantine/core";
import { useState } from "react";
import { Link } from "react-router-dom";

import { useCartoes, useConexao } from "../aoVivo/AoVivoProvider";
import { CardPulseira, estadoDoCartao } from "../componentes/CardPulseira";

const JANELAS = [
  { value: "60", label: "1 min" },
  { value: "300", label: "5 min" },
  { value: "900", label: "15 min" },
];
const CHAVE_JANELA = "dashboard.janela";
const CHAVE_ZONA = "dashboard.zona";
const TODAS = "__todas__";
const SEM_ZONA = "__sem_zona__";

function lerSalvo(chave: string, padrao: string): string {
  try {
    return localStorage.getItem(chave) ?? padrao;
  } catch {
    return padrao;
  }
}

function salvar(chave: string, valor: string) {
  try {
    localStorage.setItem(chave, valor);
  } catch {
    // armazenamento indisponível: só não lembra a escolha
  }
}

function janelaSalva(): string {
  try {
    const v = localStorage.getItem(CHAVE_JANELA);
    if (v && JANELAS.some((j) => j.value === v)) return v;
  } catch {
    // armazenamento indisponível (janela privada etc.)
  }
  return "300";
}

export function BadgeConexao() {
  const conexao = useConexao();
  if (conexao === "ao_vivo") return <Badge color="green" variant="dot">Ao vivo</Badge>;
  if (conexao === "conectando") return <Badge color="gray" variant="dot">Conectando…</Badge>;
  return (
    <Badge color="orange" variant="dot">
      Reconectando…
    </Badge>
  );
}

export function Dashboard() {
  const cartoes = useCartoes();
  const conexao = useConexao();
  const [janela, setJanela] = useState(janelaSalva);
  const [zonaSalva, setZona] = useState(() => lerSalvo(CHAVE_ZONA, TODAS));

  function trocarJanela(v: string) {
    setJanela(v);
    salvar(CHAVE_JANELA, v);
  }

  function trocarZona(v: string) {
    setZona(v);
    salvar(CHAVE_ZONA, v);
  }

  // Zonas que aparecem agora (cada pulseira está na zona do AP mais próximo).
  const zonas = [...new Set(cartoes.map((c) => c.zona).filter((z): z is string => !!z))].sort((a, b) =>
    a.localeCompare(b, "pt-BR"),
  );
  const temSemZona = cartoes.some((c) => !c.zona);
  const opcoesZona = [
    { value: TODAS, label: "Todas" },
    ...zonas.map((z) => ({ value: z, label: z })),
    ...(temSemZona && zonas.length > 0 ? [{ value: SEM_ZONA, label: "Sem zona" }] : []),
  ];
  // zona salva que não existe mais (pulseiras saíram dela): mostra todas
  const zona = opcoesZona.some((o) => o.value === zonaSalva) ? zonaSalva : TODAS;
  const visiveis = cartoes.filter((c) =>
    zona === TODAS ? true : zona === SEM_ZONA ? !c.zona : c.zona === zona,
  );

  const contagem = { online: 0, offline: 0, sem_dados: 0 };
  for (const c of visiveis) {
    const e = estadoDoCartao(c);
    if (e === "sem_dados") contagem.sem_dados++;
    else if (e === "offline") contagem.offline++;
    else contagem.online++;
  }

  return (
    <>
      <Group justify="space-between" mb="md" gap="sm">
        <Group gap="sm">
          <Title order={2}>Dashboard</Title>
          <BadgeConexao />
        </Group>
        <Group gap="md">
          <Text size="sm" c="dimmed">
            {contagem.online} online · {contagem.offline} sem sinal · {contagem.sem_dados} sem dados
          </Text>
          <SegmentedControl size="xs" data={JANELAS} value={janela} onChange={trocarJanela} />
        </Group>
      </Group>

      {opcoesZona.length > 2 && (
        <Group mb="md" gap="sm">
          <Text size="sm" c="dimmed">
            Zona:
          </Text>
          <SegmentedControl data={opcoesZona} value={zona} onChange={trocarZona} />
        </Group>
      )}

      {conexao === "conectando" && cartoes.length === 0 && <Loader />}
      {conexao !== "conectando" && cartoes.length === 0 && (
        <Alert color="blue" title="Nenhuma pulseira ativa">
          Cadastre ou ative uma pulseira na tela <Link to="/pulseiras">Pulseiras</Link>. Os cards aparecem aqui sem
          recarregar.
        </Alert>
      )}

      <SimpleGrid cols={{ base: 1, sm: 2, lg: 3, xl: 4 }}>
        {visiveis.map((c) => (
          <CardPulseira key={c.pulseira_id} c={c} janelaS={Number(janela)} />
        ))}
      </SimpleGrid>
    </>
  );
}
