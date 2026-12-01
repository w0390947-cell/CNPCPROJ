import type { ReactNode } from 'react';

export function EvidenceSection({
  title,
  children,
  heading: Heading = 'h3',
  collapsible = false,
  className,
  titleClassName,
  label,
}: {
  title: string;
  children: ReactNode;
  heading?: 'h2' | 'h3' | 'h5';
  collapsible?: boolean;
  className?: string;
  titleClassName?: string;
  label?: string;
}) {
  if (collapsible) {
    return (
      <details className={className} aria-label={label}>
        <summary className={titleClassName}>{title}</summary>
        {children}
      </details>
    );
  }
  return (
    <section className={className} aria-label={label}>
      <Heading className={titleClassName}>{title}</Heading>
      {children}
    </section>
  );
}
