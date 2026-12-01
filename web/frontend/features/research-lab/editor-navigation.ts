export const editorSections = [
  ['case-catalog', '算例目录'],
  ['case-parameters', '基本参数'],
  ['case-network', '接线'],
  ['case-devices', '设备与负荷'],
  ['case-curves', '预测曲线'],
  ['case-events', '事件编排'],
] as const;

export type EditorSection = (typeof editorSections)[number][0];

export function networkRowId(kind: 'bus' | 'branch', id: string) {
  return `case-network-${kind}-${id}`;
}

export function focusEditorTarget(id: string) {
  const target = document.getElementById(id);
  if (!target) return;
  for (let node: HTMLElement | null = target; node; node = node.parentElement) {
    if (node instanceof HTMLDetailsElement) node.open = true;
  }
  const focusTarget =
    target instanceof HTMLDetailsElement
      ? target.querySelector('summary')
      : target;
  focusTarget?.focus({ preventScroll: true });
  focusTarget?.scrollIntoView({ block: 'start', inline: 'nearest' });
}
