import type { ReactNode } from 'react';
import { editorSections, type EditorSection } from './editor-navigation';
import css from './style.module.css';

export function EditorPages({
  toolbar,
  section,
  onSelect,
  pages,
}: {
  toolbar: ReactNode;
  section: EditorSection;
  onSelect: (section: EditorSection) => void;
  pages: Record<EditorSection, ReactNode>;
}) {
  return (
    <>
      <div className={css.editorNavigation}>
        {toolbar}
        <nav className={css.sectionNav} aria-label="算例分区">
          {editorSections.map(([id, label]) => (
            <button
              type="button"
              key={id}
              aria-controls={id}
              aria-current={id === section ? 'page' : undefined}
              onClick={() => {
                if (id !== section) onSelect(id);
              }}
            >
              {label}
            </button>
          ))}
        </nav>
      </div>
      {editorSections.map(([id, label]) => (
        <section
          key={id}
          id={id}
          className={`${css.panel} ${css.editorPage}`}
          aria-labelledby={`${id}-heading`}
          hidden={id !== section}
        >
          <h2
            className={css.editorPageTitle}
            id={`${id}-heading`}
            tabIndex={-1}
          >
            {label}
          </h2>
          {pages[id]}
        </section>
      ))}
    </>
  );
}
