export type TopologyPoint = { x: number; y: number };
export type RadialTopology = {
  buses: readonly string[];
  branches: readonly { parent: number; child: number }[];
  slack: number;
};

export function radialTopologyLayout(net: RadialTopology) {
  const children = net.buses.map(() => [] as number[]);
  net.branches.forEach(({ parent, child }) => {
    if (children[child]) children[parent]?.push(child);
  });
  const points = net.buses.map(() => ({ x: 0, y: 0 }));
  const seen = new Set<number>();
  let leaf = 0;
  let depthMax = 0;

  function place(index: number, depth: number): number {
    seen.add(index);
    depthMax = Math.max(depthMax, depth);
    const descendants: number[] = [];
    for (const child of children[index]) {
      if (!seen.has(child)) descendants.push(place(child, depth + 1));
    }
    const x = descendants.length
      ? (descendants[0] + descendants[descendants.length - 1]) / 2
      : 110 + leaf++ * 220;
    points[index] = { x, y: 55 + depth * 120 };
    return x;
  }

  if (net.buses.length) place(children[net.slack] ? net.slack : 0, 0);
  net.buses.forEach((_, index) => {
    if (!seen.has(index)) place(index, 0);
  });
  return {
    points,
    width: Math.max(220, leaf * 220),
    height: 110 + depthMax * 120,
  };
}
