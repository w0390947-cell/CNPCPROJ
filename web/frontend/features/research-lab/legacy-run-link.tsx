'use client';
import { useEffect, useState } from 'react';
import Link from 'next/link';
import { researchApi } from './client';
import { simulationPages } from '@/shared/lib/simulation-pages';

export function LegacyRunLink({ id }: { id: string }) {
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    researchApi
      .input(id)
      .then((input) => {
        if (!active) return;
        const scenario = input.request.scenario_type ?? 'single_microgrid';
        if (!Object.hasOwn(simulationPages, scenario)) throw new Error('任务不存在或已下线。');
        const path = simulationPages[scenario].href;
        window.location.replace(path + '?simulation=' + encodeURIComponent(id));
      })
      .catch((cause: unknown) => {
        if (active) setError(String(cause));
      });
    return () => {
      active = false;
    };
  }, [id]);
  return (
    <main>
      <output>{error || '正在定位运行记录…'}</output>
      <p>
        <Link href="/research">编辑研发算例</Link>
      </p>
    </main>
  );
}
