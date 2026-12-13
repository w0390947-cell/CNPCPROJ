import { readFileSync, readdirSync } from 'node:fs';
import { join, relative, resolve, sep } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
import ts from 'typescript';

const productionRoots = [
  'app',
  'components',
  'features',
  'hooks',
  'lib',
  'shared',
];
const portable = (path) => path.split(sep).join('/');
const sourceFile = /(?<!\.d|\.test|\.spec)\.[cm]?[jt]sx?$/;

function* files(directory) {
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) yield* files(path);
    else if (entry.isFile() && sourceFile.test(entry.name)) yield path;
  }
}

function* dependencies(node) {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
    if (node.moduleSpecifier) yield node.moduleSpecifier;
  } else if (
    ts.isImportEqualsDeclaration(node) &&
    ts.isExternalModuleReference(node.moduleReference)
  ) {
    if (node.moduleReference.expression) yield node.moduleReference.expression;
  } else if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument)) {
    yield node.argument.literal;
  } else if (ts.isCallExpression(node)) {
    const target = node.expression;
    if (
      target.kind === ts.SyntaxKind.ImportKeyword ||
      (ts.isIdentifier(target) && target.text === 'require')
    ) {
      if (node.arguments.length > 0) yield node.arguments[0];
    }
  }
  for (const child of node.getChildren()) yield* dependencies(child);
}

export function checkFrontend(root, { features, shells }) {
  const manifest = ts.readConfigFile(
    join(root, 'tsconfig.json'),
    ts.sys.readFile,
  );
  if (manifest.error)
    throw new Error(
      ts.flattenDiagnosticMessageText(manifest.error.messageText, '\n'),
    );
  const { options, errors } = ts.parseJsonConfigFileContent(
    manifest.config,
    ts.sys,
    root,
  );
  if (errors.length)
    throw new Error(
      ts.flattenDiagnosticMessageText(errors[0].messageText, '\n'),
    );
  const cache = ts.createModuleResolutionCache(root, (path) => path, options);
  const knownConsumers = new Set([
    ...features.map((entry) => entry.name),
    ...Object.values(shells),
  ]);
  const findings = [];
  const ownerOf = (location) =>
    features.find(({ path }) => location.startsWith(path + '/'));
  for (const path of Object.keys(shells)) {
    if (!ts.sys.fileExists(join(root, path)))
      findings.push(`DOC-02 ${path} missing frontend consumer`);
  }
  for (const feature of features) {
    for (const consumer of feature.allowed_consumers ?? []) {
      if (!knownConsumers.has(consumer))
        findings.push(`DOC-02 ${feature.path} unknown consumer ${consumer}`);
    }
  }
  for (const directory of productionRoots) {
    const absolute = join(root, directory);
    if (!ts.sys.directoryExists(absolute)) continue;
    for (const path of files(absolute)) {
      const location = portable(relative(root, path));
      const owner = ownerOf(location);
      if (!owner && directory === 'features')
        findings.push(`DOC-02 ${location} unregistered feature`);
      const source = ts.createSourceFile(
        path,
        readFileSync(path, 'utf8'),
        ts.ScriptTarget.Latest,
        true,
      );
      for (const imported of dependencies(source)) {
        const { line } = source.getLineAndCharacterOfPosition(
          imported.getStart(source),
        );
        const issue = (message) =>
          findings.push(`FE-02 ${location}:${line + 1} ${message}`);
        if (!ts.isStringLiteralLike(imported)) {
          issue('use a literal module path');
          continue;
        }
        if (!imported.text.startsWith('.') && !imported.text.startsWith('@/'))
          continue;
        const resolution = ts.resolveModuleName(
          imported.text,
          path,
          options,
          ts.sys,
          cache,
        ).resolvedModule;
        if (!resolution) continue; // The TypeScript gate reports unresolved application imports.
        const target = portable(relative(root, resolution.resolvedFileName));
        const provider = ownerOf(target);
        if (directory === 'shared' && /^(app|features)\//.test(target))
          issue(`shared code imports ${target}`);
        if (directory === 'features' && target.startsWith('app/'))
          issue(`feature imports ${target}`);
        if (!provider || provider === owner) continue;
        const publicModule = target
          .slice(provider.path.length + 1)
          .replace(/\.[cm]?[jt]sx?$/, '');
        const consumer = owner?.name ?? shells[location];
        if (!provider.public_modules.includes(publicModule))
          issue(`private feature import ${target}`);
        else if (
          provider.allowed_consumers &&
          !provider.allowed_consumers.includes(consumer)
        ) {
          issue(`unregistered consumer of ${provider.name}`);
        }
      }
    }
  }
  return [...new Set(findings)].sort();
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(resolve(process.argv[1])).href
) {
  const root = fileURLToPath(new URL('..', import.meta.url));
  const findings = checkFrontend(root, JSON.parse(readFileSync(0, 'utf8')));
  if (findings.length) {
    console.error(findings.join('\n'));
    process.exitCode = 1;
  } else {
    console.log('Frontend feature boundaries verified.');
  }
}
