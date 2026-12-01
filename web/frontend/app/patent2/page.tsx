import { redirect } from 'next/navigation';
import { simulationPages } from '@/shared/lib/simulation-pages';

export default async function Page({
  searchParams,
}: {
  searchParams: Promise<{ simulation?: string | string[] }>;
}) {
  const { simulation } = await searchParams;
  const id = Array.isArray(simulation) ? simulation[0] : simulation;
  const path = simulationPages.cluster_coordination.href;
  redirect(id ? `${path}?simulation=${encodeURIComponent(id)}` : path);
}
