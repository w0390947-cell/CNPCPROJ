import { download } from '@/shared/lib/download';
import { panelClassName } from '@/shared/ui/result-panel';
import panel from '@/shared/ui/result-panel.module.css';
import type { Evidence } from './client';
import { formatResearchReport } from './report';

export function ResearchRunReport({ evidence }: { evidence: Evidence }) {
  return (
    <section className={panelClassName} aria-label="实验报告">
      <h2 className={panel.title}>实验报告</h2>
      <button
        type="button"
        onClick={() =>
          download(
            evidence.status.simulation_id + '.md',
            formatResearchReport(evidence),
            'text/markdown;charset=utf-8',
          )
        }
      >
        导出实验报告
      </button>
    </section>
  );
}
