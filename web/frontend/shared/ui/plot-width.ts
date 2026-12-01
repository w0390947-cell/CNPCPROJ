import { useEffect, useState, type RefObject } from 'react';

export function usePlotWidth(
  plot: RefObject<HTMLElement | null>,
  enabled: boolean,
  initial: number,
  maximum: number,
): number {
  const [width, setWidth] = useState(initial);

  useEffect(() => {
    const element = plot.current;
    if (!enabled || !element || typeof ResizeObserver === 'undefined') return;

    let measured = 0;
    let frame: number | undefined;
    const observer = new ResizeObserver(([entry]) => {
      const available = Math.floor(entry.contentRect.width);
      if (available <= 0) return;
      const next = Math.max(240, Math.min(available, maximum));
      if (next === measured) return;
      measured = next;
      if (frame !== undefined) return;

      // Changing the SVG view box can also resize the observed plot.
      frame = window.requestAnimationFrame(() => {
        frame = undefined;
        setWidth(measured);
      });
    });
    observer.observe(element);
    return () => {
      observer.disconnect();
      if (frame !== undefined) window.cancelAnimationFrame(frame);
    };
  }, [plot, enabled, maximum]);

  return width;
}
