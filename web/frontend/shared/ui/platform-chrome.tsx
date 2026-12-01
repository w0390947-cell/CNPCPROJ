'use client';
import {
  ChevronRight,
  Factory,
  NotebookPen,
  Settings,
  Share2,
  Zap,
  type LucideIcon,
} from 'lucide-react';
import type { ReactNode } from 'react';
import { simulationPages } from '../lib/simulation-pages';
export type PlatformPageId =
  | 'research'
  | 'settings'
  | keyof typeof simulationPages;
export type PlatformNavigationItem = {
  href: string;
  icon: LucideIcon;
  id: PlatformPageId;
  label: string;
};
const navigationItems: readonly PlatformNavigationItem[] = [
  {
    id: 'single_microgrid',
    ...simulationPages.single_microgrid,
    icon: Factory,
  },
  {
    id: 'cluster_coordination',
    ...simulationPages.cluster_coordination,
    icon: Share2,
  },
  {
    id: 'research',
    label: '编辑研发算例',
    href: '/research',
    icon: NotebookPen,
  },
  { id: 'settings', label: '设置', href: '/settings', icon: Settings },
];
type PlatformHeaderProps = {
  status?: 'checking' | 'offline' | 'online';
  statusLabel?: string;
  statusContent?: ReactNode;
};
const serviceStatusLabels = {
  checking: '正在连接仿真服务',
  offline: '仿真服务未连接',
  online: '仿真服务已连接',
};
export function PlatformHeader({
  status,
  statusLabel,
  statusContent,
}: PlatformHeaderProps) {
  return (
    <header className="topbar">
      <div className="brand-mark">
        <Zap aria-hidden="true" size={21} />
        <i />
      </div>
      <div className="title-block">
        <h1>多层级微电网集群控制系统仿真平台</h1>
      </div>
      <div
        className={
          statusContent == null
            ? 'topbar-status'
            : 'topbar-status has-status-content'
        }
      >
        {statusContent ??
          (status && (
            <span className={`system-ready ${status}`}>
              <i />
              {statusLabel ?? serviceStatusLabels[status]}
            </span>
          ))}
      </div>
    </header>
  );
}
type PlatformNavigationProps = {
  activeItem?: PlatformPageId;
  isItemDisabled?: (item: PlatformNavigationItem) => boolean;
  onNavigate: (item: PlatformNavigationItem) => void;
};
export function PlatformNavigation({
  activeItem,
  isItemDisabled,
  onNavigate,
}: PlatformNavigationProps) {
  return (
    <aside className="sidebar">
      <nav aria-label="主导航">
        {navigationItems
          .map((item) => {
            const Icon = item.icon;
            const active = activeItem === item.id;
            return (
              <button
                aria-current={active ? 'page' : undefined}
                aria-label={item.label}
                className={active ? 'active' : undefined}
                disabled={isItemDisabled?.(item)}
                key={item.id}
                onClick={() => onNavigate(item)}
                title={item.label}
                type="button"
              >
                <Icon aria-hidden="true" size={20} />
                <span>{item.label}</span>
                {active && <ChevronRight aria-hidden="true" size={15} />}
              </button>
            );
          })}
      </nav>
    </aside>
  );
}
