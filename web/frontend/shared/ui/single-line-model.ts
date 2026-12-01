import {
  BusBar,
  Connection,
  LayoutEngine,
  SldDocument,
  element,
} from '@sld-kit/core';
import { radialTopologyLayout } from '../lib/radial-topology';

export type DiagramBus = { id: string; label?: string; detail?: string };
export type DiagramBranch = {
  id: string;
  label?: string;
  from: string;
  to: string;
  detail?: string;
  transformer?: boolean;
  outOfService?: boolean;
};
export type DiagramTopology = {
  buses: readonly DiagramBus[];
  branches: readonly DiagramBranch[];
  pcc?: string;
};
type Placement = ReturnType<typeof radialTopologyLayout>;
export const busKey = (index: number) => `bus-${index}`;
export const branchKey = (index: number) => `branch-${index}`;

export function singleLineModel(
  topology: DiagramTopology,
  placement?: Placement,
) {
  const { buses, branches, pcc } = topology;
  const indices = new Map(buses.map((bus, index) => [bus.id, index]));
  const lines = branches.flatMap((branch, index) => {
    const from = indices.get(branch.from);
    const to = indices.get(branch.to);
    return from === undefined || to === undefined
      ? []
      : [{ branch, key: branchKey(index), from, to }];
  });
  const root = pcc === undefined ? 0 : (indices.get(pcc) ?? 0);
  const neighbors = buses.map(
    () => [] as Array<{ index: number; key: string }>,
  );
  // Route the spanning forest from the PCC. Retain all other physical branches,
  // including ties and parallel circuits, for separate routes on the diagram.
  for (const { from, to, key } of lines) {
    neighbors[from].push({ index: to, key });
    neighbors[to].push({ index: from, key });
  }
  const visited = new Set<number>();
  const tree = [];
  const treeKeys = new Set<string>();
  for (const source of [root, ...buses.keys()]) {
    if (!buses[source] || visited.has(source)) continue;
    visited.add(source);
    const queue = [source];
    for (const parent of queue) {
      for (const { index: child, key } of neighbors[parent]) {
        if (visited.has(child)) continue;
        visited.add(child);
        queue.push(child);
        tree.push({ parent, child });
        treeKeys.add(key);
      }
    }
  }
  const radial =
    placement ??
    radialTopologyLayout({
      buses: buses.map(({ id }) => id),
      branches: tree,
      slack: root,
    });
  const ports = radial.points.map(({ x, y }) => ({ x: x - 72, y }));
  const doc = new SldDocument({}, { rows: Math.max(1, buses.length), cols: 1 });
  buses.forEach(({ id, label }, index) =>
    doc.addElement(
      BusBar.of({ id: busKey(index), label: label ?? id, row: index }),
    ),
  );
  for (const { key, from, to } of lines) {
    doc.addElement(
      Connection.of({
        id: key,
        from: element(busKey(from)),
        to: element(busKey(to)),
      }),
    );
  }
  const layout = new LayoutEngine().layout(doc);
  // Distribute short busbars through the feeder. The stock substation layout
  // uses full-width busbars and expects connections between bays.
  buses.forEach(({ id, label = id }, index) => {
    const { x, y } = ports[index];
    const text = label.length > 23 ? label.slice(0, 22) + '…' : label;
    layout.geometry.set(busKey(index), {
      kind: 'busbar',
      rect: { x: x - 8, y: y - 2, width: 160, height: 4 },
      label: id === pcc ? `${text} · PCC` : text,
      labelAt: { x: x + 9, y: y - 9 },
      textAnchor: 'start',
    });
  });
  let width = radial.width;
  const routes = lines.map((line) => {
    const { branch, key, from, to } = line;
    const a = ports[from],
      b = ports[to];
    const lower = a.y <= b.y ? b : a;
    const upper = lower === b ? a : b;
    const bend = upper.y + (lower.y - upper.y) * 0.65;
    const direct = [
      { x: a.x, y: bend },
      { x: b.x, y: bend },
    ];
    // Put ties outside the tree. Leave via the right end of the busbar.
    let points = [a, ...direct, b];
    if (!treeKeys.has(key)) {
      const lane = width + 14;
      const start = { x: a.x + 151, y: a.y };
      const end = { x: b.x + 151, y: b.y };
      const offset = a.y === b.y ? -28 : 0;
      points = [
        start,
        { x: start.x, y: start.y + offset },
        { x: lane, y: start.y + offset },
        { x: lane, y: end.y + 22 },
        { x: end.x, y: end.y + 22 },
        end,
      ];
      width += 32;
    }
    const emptySegment = { length: 0, x: a.x, y: a.y, angle: 0 };
    const middle = points.reduce<typeof emptySegment>(
      (longest, point, index) => {
        const previous = points[index - 1];
        if (!previous) return longest;
        const dx = point.x - previous.x,
          dy = point.y - previous.y;
        const length = Math.hypot(dx, dy);
        return length > longest.length
          ? {
              length,
              x: (previous.x + point.x) / 2,
              y: (previous.y + point.y) / 2,
              angle: (Math.atan2(dy, dx) * 180) / Math.PI,
            }
          : longest;
      },
      emptySegment,
    );
    layout.geometry.set(key, {
      kind: 'connection',
      points,
      symbol: branch.transformer
        ? {
            key: 'external:transformer',
            box: { x: middle.x - 11, y: middle.y - 11, width: 22, height: 22 },
          }
        : undefined,
    });
    return { ...line, points, middle };
  });
  layout.size = { width, height: radial.height + 18 };
  return { doc, layout, ports, routes };
}
