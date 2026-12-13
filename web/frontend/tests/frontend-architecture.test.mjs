import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { checkFrontend } from '../tools/check-architecture.mjs';

test('feature checks preserve public imports and find private and dynamic bypasses', () => {
  const root = mkdtempSync(join(tmpdir(), 'oilfield-frontend-architecture-'));
  function write(path, source) {
    const location = join(root, path);
    mkdirSync(dirname(location), { recursive: true });
    writeFileSync(location, source);
  }
  try {
    write(
      'tsconfig.json',
      JSON.stringify({
        compilerOptions: {
        module: 'ESNext',
          paths: { '@/*': ['./*'] },
          moduleResolution: 'Bundler',
        },
      }),
    );
    write('features/trace/index.ts', 'export { record } from "./event";');
    write('features/trace/event.ts', 'export const record = 1;');
    write('app/page.tsx', 'import { record } from "@/features/trace";');
    const manifest = {
      features: [
        {
          name: 'trace',
          path: 'features/trace',
          public_modules: ['index'],
          allowed_consumers: ['trace_page'],
        },
      ],
      shells: { 'app/page.tsx': 'trace_page' },
    };
    assert.deepEqual(checkFrontend(root, manifest), []);

    write(
      'shared/api/reexport.ts',
      'export { record } from "../../features/trace/event";',
    );
    write(
      'shared/api/dynamic.ts',
      'const target = "./reexport"; void import(target);',
    );
    write('app/other.tsx', 'import { record } from "@/features/trace";');
    write('features/other/index.ts', 'export {};');
    const findings = checkFrontend(root, manifest).join('\n');
    assert.match(findings, /unregistered consumer of trace/);
    assert.match(findings, /shared code imports features\/trace\/event\.ts/);
    assert.match(findings, /private feature import features\/trace\/event\.ts/);
    assert.match(findings, /use a literal module path/);
    assert.match(findings, /unregistered feature/);
  } finally {
    rmSync(root, { recursive: true });
  }
});
