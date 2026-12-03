import type { OperatingEvidence } from '../api/generated/local-operation';

type ViolationGroup = {
  member: string | null;
  label: string;
  count: number;
  firstMinute: number;
};

export function summarizeLocalOperation(evidence: OperatingEvidence) {
  const jointMinutes = new Set(evidence.joint_violation_minutes);
  const minutes = new Set(jointMinutes);
  const groups: ViolationGroup[] = [];
  for (const [member, rows] of Object.entries(evidence.regions)) {
    const byType = new Map<string, ViolationGroup>();
    for (const [minute, row] of rows.entries()) {
      for (const label of new Set(row.violations)) {
        minutes.add(minute);
        const previous = byType.get(label);
        if (previous) previous.count++;
        else
          byType.set(label, { member, label, count: 1, firstMinute: minute });
      }
    }
    groups.push(...byType.values());
  }
  if (jointMinutes.size) {
    groups.push({
      member: null,
      label: '集群并网点受电或功率因数',
      count: jointMinutes.size,
      firstMinute: evidence.joint_violation_minutes.reduce((first, minute) =>
        Math.min(first, minute),
      ),
    });
  }
  const completion = evidence.failure ? '现行运行未完成' : '现行运行已完成';
  return {
    headline: minutes.size ? `${completion}，存在越限` : completion,
    violationMinutes: minutes.size,
    groups: groups.sort((a, b) => a.firstMinute - b.firstMinute),
  };
}

/** Keep the clock time recorded by the simulation, regardless of the browser's time zone. */
export function localOperationMinuteLabel(start: string, minute: number) {
  const wallClock = Date.parse(start.slice(0, 19) + 'Z');
  if (!Number.isFinite(wallClock)) return `第 ${minute} 至 ${minute + 1} 分钟`;
  const timestamp = new Date(wallClock + minute * 60_000).toISOString();
  return timestamp.slice(0, 16).replace('T', ' ');
}
