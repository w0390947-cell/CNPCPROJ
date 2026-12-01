'use client';

import Image from 'next/image';
import { useMemo, type ReactNode } from 'react';
import type {
  InstalledResource,
  InventoryRegion,
  NetworkInventory,
} from '@/shared/api/generated/research-case';
import { SingleLineDiagram } from '@/shared/ui/single-line-diagram';
import type { DiagramTopology } from '@/shared/ui/single-line-model';
import { EmptyTableRow, emptyValue } from './editor-empty';
import { focusEditorTarget, networkRowId } from './editor-navigation';
import {
  inventoryBranchId,
  inventoryClusterTopology,
  inventoryNodeLabel,
  inventoryRegionTopology,
  inventoryResourceLabels,
  inventoryTies,
} from './network-inventory-topology';
import css from './style.module.css';
import view from './network-inventory.module.css';

const displayNumber = new Intl.NumberFormat('zh-CN', {
  maximumFractionDigits: 3,
});
const unit = { wind: 'MW', pv: 'kWp', storage: 'MW', svg: 'Mvar' };
const emptyTopology: DiagramTopology = { pcc: '', buses: [], branches: [] };

function Table({
  headers,
  rows,
  rowIds,
  emptyMessage = '暂无记录',
}: {
  headers: string[];
  rows: ReactNode[][];
  rowIds?: string[];
  emptyMessage?: string;
}) {
  return (
    <div className={css.inspectionTable}>
      <table>
        <thead>
          <tr>
            {headers.map((h) => (
              <th key={h} scope="col">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <EmptyTableRow columns={headers.length} message={emptyMessage} />
          )}
          {rows.map((row, i) => (
            <tr key={i} id={rowIds?.[i]} tabIndex={rowIds ? -1 : undefined}>
              {row.map((cell, j) => (
                <td key={headers[j]}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function capacities(resources: InstalledResource[]) {
  const sum = (type: InstalledResource['kind']) =>
    displayNumber.format(
      resources
        .filter((r) => r.kind === type)
        .reduce((a, r) => a + r.capacity, 0),
    );
  const energy = resources.reduce((a, r) => a + (r.energy_mwh ?? 0), 0);
  return [
    sum('wind'),
    resources.filter((r) => r.kind === 'pv').length,
    sum('pv'),
    sum('storage'),
    displayNumber.format(energy),
  ];
}

function nodeLabels(region?: InventoryRegion) {
  return new Map(region?.nodes.map((n) => [n.id, inventoryNodeLabel(n)]));
}

export function InventoryClusterOverview({
  catalog,
  emptyMessage,
}: {
  catalog?: NetworkInventory;
  emptyMessage?: string;
}) {
  const ties = useMemo(
    () => (catalog ? inventoryTies(catalog) : []),
    [catalog],
  );
  const overview = useMemo(
    () => (catalog ? inventoryClusterTopology(catalog, ties) : emptyTopology),
    [catalog, ties],
  );
  return (
    <div className={view.networkSection}>
      <h3>集群接线总览</h3>
      <SingleLineDiagram
        topology={overview}
        label="集群接线总览"
        elementLabels={{ bus: '成员单微网', branch: '跨区联络线' }}
        showBranchLabels
        emptyMessage={emptyMessage}
      />
      {(ties.length > 0 || emptyMessage) && (
        <Table
          headers={['跨区联络线', '一侧', '另一侧', '依据']}
          rows={ties.map((tie) => [
            tie.name,
            tie.firstLabel,
            tie.secondLabel,
            tie.source,
          ])}
          emptyMessage={catalog ? '暂无跨区联络线' : emptyMessage}
        />
      )}
    </div>
  );
}

export function InventoryNetwork({
  catalog,
  region,
  emptyMessage,
}: {
  catalog?: NetworkInventory;
  region?: InventoryRegion;
  emptyMessage: string;
}) {
  const ties = useMemo(
    () => (catalog ? inventoryTies(catalog) : []),
    [catalog],
  );
  const topology = useMemo(
    () => (region ? inventoryRegionTopology(region, ties) : emptyTopology),
    [region, ties],
  );
  const cluster = (catalog?.regions.length ?? 0) > 1;
  const labels = nodeLabels(region);
  const branches = region?.branches ?? [];
  const nodes = region?.nodes ?? [];
  return (
    <>
      <InventoryClusterOverview
        catalog={cluster ? catalog : undefined}
        emptyMessage={catalog && !cluster ? '单微网算例不适用' : emptyMessage}
      />
      <h3>{region ? region.title + '接线' : '区域接线'}</h3>
      <p>{region?.boundary || emptyValue}</p>
      <SingleLineDiagram
        key={region?.id}
        topology={topology}
        label={region ? region.title + '接线单线图' : '区域接线单线图'}
        emptyMessage={region ? '暂无接线记录' : emptyMessage}
        elementLabels={{ bus: '接线节点', branch: '支路' }}
        locateLabel="定位到接线明细"
        onLocate={({ kind, id }) => focusEditorTarget(networkRowId(kind, id))}
      />
      {region?.notes.map((n) => (
        <p key={n}>{n}</p>
      ))}
      <details open>
        <summary>
          支路、主变与母联（{region?.branches.length ?? emptyValue}）
        </summary>
        <Table
          headers={['支路', '端点一', '端点二', '主变容量 MVA', '依据']}
          rowIds={branches.map((_, index) =>
            networkRowId('branch', inventoryBranchId(index)),
          )}
          rows={branches.map((b) => [
            b.name,
            labels.get(b.start),
            labels.get(b.end),
            b.rating_mva ?? '—',
            b.source,
          ])}
          emptyMessage={region ? undefined : emptyMessage}
        />
      </details>
      <details>
        <summary>
          母线及线路端点（{region?.nodes.length ?? emptyValue}）
        </summary>
        <Table
          headers={['站所', '节点', '电压 kV']}
          rowIds={nodes.map((node) => networkRowId('bus', node.id))}
          rows={nodes.map((n) => [n.station, n.name, n.voltage_kv ?? '待核'])}
          emptyMessage={region ? undefined : emptyMessage}
        />
      </details>
      <details>
        <summary>母线正序短路等值阻抗</summary>
        <Table
          headers={['母线', '极大方式 Ω', '极小方式 Ω', '依据']}
          rows={(region?.impedances ?? []).map((z) => [
            labels.get(z.node),
            z.large_mode_ohm,
            z.small_mode_ohm,
            z.source,
          ])}
          emptyMessage={region ? undefined : emptyMessage}
        />
      </details>
      <details>
        <summary>联络线有功量测索引</summary>
        <ul>
          {region?.meters.map((m) => (
            <li key={m}>{m}</li>
          ))}
          {!region?.meters.length && (
            <li>{region ? '暂无记录' : emptyMessage}</li>
          )}
        </ul>
      </details>
    </>
  );
}

export function InventoryDevices({
  region,
  emptyMessage,
}: {
  region?: InventoryRegion;
  emptyMessage: string;
}) {
  const labels = nodeLabels(region);
  const nodes = region?.nodes ?? [];
  const resources = region?.resources ?? [];
  const sites = [
    ...new Set(nodes.filter((n) => !n.external).map((n) => n.station)),
  ];
  return (
    <>
      <h3>站所与装机</h3>
      <Table
        headers={[
          '站所',
          '风电 MW',
          '光伏线路',
          '光伏 kWp',
          '储能 MW',
          '储能 MWh',
        ]}
        rows={sites.map((site) => {
          const ids = new Set(
            nodes.filter((n) => n.station === site).map((n) => n.id),
          );
          return [
            site,
            ...capacities(resources.filter((r) => ids.has(r.node))),
          ];
        })}
        emptyMessage={region ? undefined : emptyMessage}
      />
      <h3>设备接入明细</h3>
      <Table
        headers={['设备或线路', '类型', '接入点', '装机容量', '依据']}
        rows={resources.map((r) => [
          r.name,
          inventoryResourceLabels[r.kind],
          labels.get(r.node),
          displayNumber.format(r.capacity) +
            ' ' +
            unit[r.kind] +
            (r.energy_mwh === null ? '' : ' / ' + r.energy_mwh + ' MWh'),
          r.source,
        ])}
        emptyMessage={region ? undefined : emptyMessage}
      />
    </>
  );
}

export function InventorySummary({
  catalog,
  region,
  select,
  emptyMessage,
}: {
  catalog?: NetworkInventory;
  region?: InventoryRegion;
  select: (index: number) => void;
  emptyMessage: string;
}) {
  const regions = catalog?.regions ?? [];
  const cluster = regions.length > 1;
  return (
    <>
      <Table
        headers={[
          '区域',
          '风电 MW',
          '光伏线路',
          '光伏 kWp',
          '储能 MW',
          '储能 MWh',
        ]}
        rows={[
          ...regions.map((r, index) => [
            cluster ? (
              <button
                type="button"
                key={r.id}
                aria-current={r.id === region?.id ? 'true' : undefined}
                onClick={() => select(index)}
              >
                {r.title}
              </button>
            ) : (
              r.title
            ),
            ...capacities(r.resources),
          ]),
          ...(cluster
            ? [['集群合计', ...capacities(regions.flatMap((r) => r.resources))]]
            : []),
        ]}
        emptyMessage={catalog ? undefined : emptyMessage}
      />
      <details>
        <summary>原始资料与 SHA-256</summary>
        {region?.diagram_png ? (
          <figure className={view.diagram}>
            <Image
              unoptimized
              loading="lazy"
              width={region.diagram_width}
              height={region.diagram_height}
              alt={region.title + '原始一次接线图'}
              src={'data:image/png;base64,' + region.diagram_png}
            />
            <figcaption>{region.diagram_caption}</figcaption>
          </figure>
        ) : (
          <p>{region ? '暂无原始接线图' : emptyMessage}</p>
        )}
        <Table
          headers={['文件', '内容摘要']}
          rows={(catalog?.sources ?? []).map((s) => [
            s.filename,
            <code className={css.revision} key={s.filename}>{s.sha256}</code>,
          ])}
          emptyMessage={catalog ? undefined : emptyMessage}
        />
      </details>
    </>
  );
}
