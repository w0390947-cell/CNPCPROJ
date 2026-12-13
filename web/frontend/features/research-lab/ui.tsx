'use client';

import { useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import type {
  InventoryRegion,
  NetworkResearchCase,
  OpenedResearchCase,
  SingleFleetProfile,
} from '@/shared/api/generated/research-case';
import { getHealth } from '@/shared/api/simulation-client';
import {
  PlatformHeader,
  PlatformNavigation,
} from '@/shared/ui/platform-chrome';
import workspace from '@/shared/ui/scientific-workspace.module.css';
import { CasePicker } from './case-picker';
import { CaseSaveDialog } from './case-save-dialog';
import { emptyCaseHint } from './editor-empty';
import { researchApi } from './client';
import { ComposeCluster } from './compose-cluster';
import { CreateRegion } from './create-region';
import { CaseEvents } from './case-events';
import { CaseParameters } from './case-parameters';
import { focusEditorTarget, type EditorSection } from './editor-navigation';
import { EditorPages } from './editor-pages';
import { FleetStartupEditor } from './fleet-startup-editor';
import { FleetBranches } from './fleet-profile-editor';
import { FleetForecasts } from './fleet-forecasts';
import { FleetDevices, FleetTopologyTools } from './fleet-model-editor';
import { InventoryDevices, InventoryNetwork } from './network-inventory-view';
import catalog from './case-catalog.module.css';
import css from './style.module.css';

export function ResearchLab({
  returnPage,
}: {
  returnPage?: { href: string; label: string };
}) {
  const router = useRouter();
  const [service, setService] = useState<'checking' | 'online' | 'offline'>(
    'checking',
  );
  const [draft, setDraft] = useState<NetworkResearchCase>();
  const [section, setSection] = useState<EditorSection>('case-catalog');
  const [base, setBase] = useState<{
    id: string;
    opened: OpenedResearchCase;
  }>();
  const [saveChoice, setSaveChoice] = useState(false);
  const [regionIndex, setRegionIndex] = useState(0);
  const [generation, setGeneration] = useState(0);
  const [catalogGeneration, setCatalogGeneration] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const lock = useRef(false);
  const creationId = useRef('');
  const pendingFocus = useRef('');
  const dirty = Boolean(draft && draft !== base?.opened.case);

  useEffect(() => {
    let active = true;
    let timer: number;
    async function checkService() {
      const online = await getHealth().then(
        (health) => health.status === 'ok',
        () => false,
      );
      if (active) {
        setService(online ? 'online' : 'offline');
        timer = window.setTimeout(checkService, 15000);
      }
    }
    void checkService();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    if (!busy && pendingFocus.current) {
      focusEditorTarget(pendingFocus.current);
      pendingFocus.current = '';
    }
  }, [busy, generation, section]);

  const region = draft?.network.regions[regionIndex];
  const profile =
    draft?.fleet_profile ??
    (region ? draft?.region_profiles?.[region.id] : undefined);
  const member =
    draft?.member_cases[regionIndex] ?? draft?.member_sources?.[regionIndex];
  const eventClock =
    draft?.fleet_profile ?? Object.values(draft?.region_profiles ?? {})[0];
  const regions = draft?.network.regions ?? [];
  const profileEmpty = draft ? '当前区域暂无仿真输入' : emptyCaseHint;
  const caseTitle = draft?.title.trim() || '未命名算例';
  const editingCluster = Boolean(draft?.cluster_limits && regions.length > 1);

  function selectSection(next: EditorSection) {
    pendingFocus.current = `${next}-heading`;
    setSection(next);
  }

  function install(
    next: NetworkResearchCase,
    {
      saved,
      page = section,
      region = 0,
    }: { saved?: typeof base; page?: EditorSection; region?: number } = {},
  ) {
    creationId.current = crypto.randomUUID().replaceAll('-', '');
    pendingFocus.current = 'case-context';
    setDraft(next);
    setBase(saved);
    setSaveChoice(false);
    setSection(page);
    setRegionIndex(region);
    setGeneration((value) => value + 1);
  }

  function changeModel(
    nextRegion: InventoryRegion,
    nextProfile: SingleFleetProfile,
  ) {
    if (!draft || lock.current || !profile) return;
    const regions = draft.network.regions.map((value) =>
      value.id === nextRegion.id ? nextRegion : value,
    );
    changeDraft({
      ...draft,
      network: { ...draft.network, regions },
      ...(draft.region_profiles
        ? {
            region_profiles: {
              ...draft.region_profiles,
              [nextRegion.id]: nextProfile,
            },
          }
        : { fleet_profile: nextProfile }),
    });
  }

  function changeDraft(next: NetworkResearchCase) {
    setDraft(next);
    setError('');
    setMessage('');
  }

  function changeProfile(change: Partial<SingleFleetProfile>) {
    if (region && profile) changeModel(region, { ...profile, ...change });
  }

  async function act(work: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError('');
    try {
      await work();
    } catch (e) {
      pendingFocus.current = 'case-error';
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }

  function canReplaceDraft() {
    return !dirty || confirm('当前草稿有未保存的改动，是否放弃并继续？');
  }

  async function openSaved(id: string, revision?: string) {
    if (!canReplaceDraft()) return;
    const opened = await researchApi.openEditorCase(id, revision);
    install(opened.case, { saved: { id, opened } });
    setMessage(revision ? '已打开成员版本' : '');
  }

  async function saveCase(mode: 'copy' | 'update') {
    if (!draft) return;
    const payload = { ...draft, events: draft.events ?? [] };
    let saved: NonNullable<typeof base>;
    if (mode === 'update' && base) {
      const opened = await researchApi.updateCase(
        base.id,
        base.opened.input_sha256,
        payload,
      );
      saved = { id: base.id, opened };
    } else {
      const entry = await researchApi.saveCase(creationId.current, payload);
      const opened = await researchApi.openEditorCase(entry.case_id);
      saved = { id: entry.case_id, opened };
    }
    install(saved.opened.case, {
      saved,
      page: section,
      region: regionIndex,
    });
    setCatalogGeneration((value) => value + 1);
    setMessage(mode === 'update' ? '原算例已更新' : '新算例已保存');
  }

  return (
    <div className={`control-room ${workspace.scope} ${workspace.palette}`}>
      <a className="skip-link" href="#research-workspace">
        跳到研发工作区
      </a>
      <PlatformHeader status={service} />
      <PlatformNavigation
        activeItem="research"
        onNavigate={(item) => {
          if (item.id !== 'research') router.push(item.href);
        }}
      />
      <main
        className="workspace"
        id="research-workspace"
        aria-label="编辑研发算例"
        tabIndex={-1}
      >
        {returnPage && (
          <header className={`${workspace.toolbar} ${css.editorIntro}`}>
            <a className={workspace.actionLink} href={returnPage.href}>
              返回{returnPage.label}
            </a>
          </header>
        )}
        <div className={css.lab}>
          {error && (
            <p id="case-error" tabIndex={-1} role="alert">
              {error}
            </p>
          )}
          <output aria-live="polite">{busy ? '正在处理…' : message}</output>
          <fieldset disabled={busy}>
            <EditorPages
              toolbar={
                draft && (
                  <section
                    className={css.caseToolbar}
                    aria-labelledby="case-context"
                  >
                    <div className={css.caseIdentity}>
                      <h2 id="case-context" tabIndex={-1} title={caseTitle}>
                        {caseTitle}
                      </h2>
                      <small aria-live="polite" data-dirty={dirty}>
                        {dirty ? '未保存' : '已保存'}
                      </small>
                    </div>
                    {editingCluster && (
                      <label className={css.regionPicker}>
                        编辑区域
                        <select
                          value={regionIndex}
                          onChange={(event) =>
                            setRegionIndex(Number(event.target.value))
                          }
                        >
                          {regions.map((value, index) => (
                            <option key={value.id} value={index}>
                              {value.title}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    <button
                      type="button"
                      className={css.primary}
                      disabled={
                        !draft.title.trim() ||
                        !(base || draft.cluster_limits || profile)
                      }
                      onClick={() => {
                        if (base) setSaveChoice(true);
                        else void act(() => saveCase('copy'));
                      }}
                    >
                      保存算例
                    </button>
                  </section>
                )
              }
              section={section}
              onSelect={selectSection}
              pages={{
                'case-catalog': (
                  <div className={catalog.layout}>
                    <CasePicker
                      key={catalogGeneration}
                      open={(id) => act(() => openSaved(id))}
                    />
                    <div className={catalog.newCases}>
                      <CreateRegion
                        create={(next) => {
                          if (!canReplaceDraft()) return;
                          install(next);
                          setError('');
                          setMessage('已创建单微网草稿');
                        }}
                      />
                      <ComposeCluster
                        draft={draft}
                        act={act}
                        install={(next) => {
                          install(next);
                          setMessage('集群草稿已创建');
                        }}
                      />
                    </div>
                  </div>
                ),
                'case-parameters': (
                  <CaseParameters
                    key={generation}
                    draft={draft}
                    profile={profile}
                    region={region}
                    member={editingCluster ? member : undefined}
                    editTitle={(title) => {
                      if (draft) changeDraft({ ...draft, title });
                    }}
                    editProfile={changeProfile}
                    editCluster={(patch) => {
                      if (draft?.cluster_limits)
                        changeDraft({
                          ...draft,
                          cluster_limits: { ...draft.cluster_limits, ...patch },
                        });
                    }}
                    selectRegion={setRegionIndex}
                    openMember={({ case_id, input_sha256 }) =>
                      void act(() => openSaved(case_id, input_sha256))
                    }
                  />
                ),
                'case-network': (
                  <>
                    <fieldset key={`${generation}:${region?.id}`}>
                      <FleetTopologyTools
                        region={region}
                        profile={profile}
                        change={changeModel}
                        emptyMessage={profileEmpty}
                      />
                      <FleetBranches
                        profile={profile}
                        edit={changeProfile}
                        emptyMessage={profileEmpty}
                      />
                    </fieldset>
                    <InventoryNetwork
                      catalog={draft?.network}
                      region={region}
                      emptyMessage={emptyCaseHint}
                    />
                  </>
                ),
                'case-devices': (
                  <>
                    <fieldset key={`${generation}:${region?.id}`}>
                      <FleetDevices
                        region={region}
                        profile={profile}
                        change={changeModel}
                        emptyMessage={profileEmpty}
                      />
                    </fieldset>
                    {profile && <FleetStartupEditor profile={profile} edit={changeProfile} />}
                    <InventoryDevices
                      region={region}
                      emptyMessage={emptyCaseHint}
                    />
                  </>
                ),
                'case-curves': (
                  <FleetForecasts
                    key={`${generation}:${region?.id}`}
                    profile={profile}
                    region={region}
                    readOnly={false}
                    active={section === 'case-curves'}
                    edit={changeProfile}
                    emptyMessage={profileEmpty}
                  />
                ),
                'case-events': (
                  <CaseEvents
                    key={generation}
                    events={draft?.events ?? []}
                    executionEvents={draft?.execution_events ?? []}
                    storageEnergyEvents={draft?.storage_energy_events ?? []}
                    deviceCommandEvents={draft?.device_command_events ?? []}
                    regions={regions}
                    profileFor={(id) =>
                      draft?.region_profiles?.[id] ??
                      (regions[0]?.id === id
                        ? (draft?.fleet_profile ?? undefined)
                        : undefined)
                    }
                    region={region?.id}
                    clock={eventClock}
                    readOnly={false}
                    onChange={(change) => {
                      if (draft) changeDraft({ ...draft, ...change });
                    }}
                  />
                ),
              }}
            />
          </fieldset>
          {saveChoice && base && (
            <CaseSaveDialog
              original={base.opened.case.title}
              cancel={() => setSaveChoice(false)}
              choose={(mode) => {
                setSaveChoice(false);
                void act(() => saveCase(mode));
              }}
            />
          )}
        </div>
      </main>
    </div>
  );
}
