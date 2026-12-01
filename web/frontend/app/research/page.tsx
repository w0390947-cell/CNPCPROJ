import { LegacyRunLink, ResearchLab } from '@/features/research-lab';
import { simulationPages } from '@/shared/lib/simulation-pages';

type Query = Record<string, string | string[] | undefined>;
function first(value: Query[string]) {
  return Array.isArray(value) ? value[0] : value;
}

export default async function ResearchPage({
  searchParams,
}: {
  searchParams: Promise<Query>;
}) {
  const query = await searchParams;
  const candidate = first(query.scenario);
  const scenario =
    candidate && Object.hasOwn(simulationPages, candidate)
      ? (candidate as keyof typeof simulationPages)
      : undefined;
  const returnPage = scenario ? simulationPages[scenario] : undefined;
  const job = first(query.simulation) ?? '';
  if (job) return <LegacyRunLink id={job} />;
  return <ResearchLab returnPage={returnPage} />;
}
