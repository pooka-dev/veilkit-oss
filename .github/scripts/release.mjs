#!/usr/bin/env node
// Release version planning + release notes (GitHub Actions only, no dependencies).
//
// Tag scheme
//   stable : vX.Y.Z            → GitHub Release (prod)
//   canary : vX.Y.Z-canary.N   → GitHub pre-release (sandbox). X.Y.Z = latest stable patch+1
//
// Subcommands (results go to GITHUB_OUTPUT as key=value, stdout when run locally)
//   canary                                  develop HEAD → next canary version
//   stable --bump <patch|minor|major>       latest canary → prod version (+ main hotfix back-merge check)
//          [--base <ref>] [--main <ref>]
//   hotfix                                  main HEAD → patch hotfix version + canary re-tag plan
//   set-version <X.Y.Z> [file...]           write the version into the given manifests / lockfiles
//                                           (package.json, package-lock.json, pyproject.toml,
//                                           Cargo.toml, uv.lock, Cargo.lock). No files = apps/*/package.json

import { execFileSync } from 'node:child_process';
import {
  appendFileSync,
  existsSync,
  readdirSync,
  readFileSync,
  realpathSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import { fileURLToPath } from 'node:url';

// Whether the module is run directly. import.meta.url is a realpath, so running through a symlinked
// path (/var → /private/var, ...) breaks a plain URL comparison and silently skips main → compare realpaths.
export function isMainModule(metaUrl) {
  if (!process.argv[1]) return false;
  try {
    return (
      realpathSync(process.argv[1]) === realpathSync(fileURLToPath(metaUrl))
    );
  } catch {
    return false;
  }
}

const STABLE_RE = /^v(\d+)\.(\d+)\.(\d+)$/;
const CANARY_RE = /^v(\d+)\.(\d+)\.(\d+)-canary\.(\d+)$/;
const COMMIT_RE = /^(\w+)(?:\(([^)]+)\))?(!)?:\s*(.+)$/;
const RELEASE_COMMIT_PREFIX = 'chore(release):';
// Without a previous tag the whole history (1k+ commits) would land in the notes, close to the
// GitHub body limit (125k) → omit it.
const INITIAL_NOTES =
  'Initial release — no previous tag (full history omitted).\n';

const SECTIONS = [
  ['feat', '✨ Features'],
  ['fix', '🐛 Bug Fixes'],
  ['perf', '⚡ Performance'],
  ['refactor', '♻️ Refactoring'],
  ['revert', '⏪ Reverts'],
  ['docs', '📝 Documentation'],
  ['test', '✅ Tests'],
  ['build', '📦 Build'],
  ['ci', '👷 CI'],
  ['style', '💄 Style'],
  ['chore', '🔧 Chores'],
];

// ─── pure ───────────────────────────────────────────────────

export function parseTag(tag) {
  const canary = CANARY_RE.exec(tag);
  if (canary) {
    const [, major, minor, patch, n] = canary.map(Number);
    return { major, minor, patch, canary: n };
  }
  const stable = STABLE_RE.exec(tag);
  if (stable) {
    const [, major, minor, patch] = stable.map(Number);
    return { major, minor, patch, canary: null };
  }
  return null;
}

// A stable is greater than any canary of the same X.Y.Z (semver pre-release rule).
export function compareVersions(a, b) {
  for (const key of ['major', 'minor', 'patch']) {
    if (a[key] !== b[key]) return a[key] - b[key];
  }
  if (a.canary === b.canary) return 0;
  if (a.canary === null) return 1;
  if (b.canary === null) return -1;
  return a.canary - b.canary;
}

export function bump(version, kind) {
  const { major, minor, patch } = version;
  switch (kind) {
    case 'major':
      return { major: major + 1, minor: 0, patch: 0, canary: null };
    case 'minor':
      return { major, minor: minor + 1, patch: 0, canary: null };
    case 'patch':
      return { major, minor, patch: patch + 1, canary: null };
    default:
      throw new Error(`unknown bump kind: ${kind}`);
  }
}

export function formatVersion({ major, minor, patch, canary }) {
  const core = `${major}.${minor}.${patch}`;
  return canary === null ? core : `${core}-canary.${canary}`;
}

export function classifyTags(tags) {
  const parsed = tags
    .map((tag) => ({ tag, version: parseTag(tag) }))
    .filter((t) => t.version !== null)
    .sort((a, b) => compareVersions(a.version, b.version));
  return {
    stables: parsed.filter((t) => t.version.canary === null),
    canaries: parsed.filter((t) => t.version.canary !== null),
  };
}

export function canariesUpTo(canaries, baseTag) {
  const base = canaries.find((c) => c.tag === baseTag);
  if (!base) return canaries;
  return canaries.filter((c) => compareVersions(c.version, base.version) <= 0);
}

export function latestStableVersion(stables) {
  return stables.length > 0
    ? stables[stables.length - 1].version
    : { major: 0, minor: 1, patch: 0, canary: null };
}

export function nextCanaryVersion(stables, canaries) {
  const base = bump(latestStableVersion(stables), 'patch');
  const sameBase = canaries.filter(
    (c) => compareVersions({ ...c.version, canary: null }, base) === 0,
  );
  const n =
    sameBase.length > 0 ? sameBase[sameBase.length - 1].version.canary + 1 : 1;
  return { ...base, canary: n };
}

export function parseCommit({ sha, subject, body, author }) {
  const match = COMMIT_RE.exec(subject);
  const breaking = /^BREAKING[ -]CHANGE:/m.test(body);
  if (!match) {
    return {
      sha,
      author,
      type: 'other',
      scope: null,
      breaking,
      description: subject,
    };
  }
  const [, type, scope, bang, description] = match;
  return {
    sha,
    author,
    type: type.toLowerCase(),
    scope: scope ?? null,
    breaking: breaking || bang === '!',
    description,
  };
}

export function isReleaseCommit(subject) {
  return subject.startsWith(RELEASE_COMMIT_PREFIX);
}

// Commit types that do not affect the shipped artifact. If only these types landed since the
// previous tag, release / deploy is skipped.
//   docs = documentation, ci = GitHub Actions / release scripts.
//   Commits that change shipped artifacts (deploy scripts, Dockerfile) use build / fix, not ci.
export const NON_DEPLOY_TYPES = new Set(['docs', 'ci']);

// An empty list / release commits only = not skipped.
export function isNonDeployOnly(commits) {
  const relevant = commits.filter((c) => !isReleaseCommit(c.subject));
  return (
    relevant.length > 0 &&
    relevant.every((c) => NON_DEPLOY_TYPES.has(parseCommit(c).type))
  );
}

// With commitUrl, link there (PR body = PR commits tab); otherwise the repo commit page.
export function renderNotes(
  commits,
  { repoUrl, previousTag, currentTag = 'HEAD', commitUrl },
) {
  const parsed = commits
    .filter((c) => !isReleaseCommit(c.subject))
    .map(parseCommit);
  if (parsed.length === 0)
    return 'No changes (merge / back-merge commits only).\n';

  const line = (c) => {
    const scope = c.scope ? `**${c.scope}**: ` : '';
    const url = commitUrl
      ? commitUrl(c.sha)
      : repoUrl
        ? `${repoUrl}/commit/${c.sha}`
        : null;
    const link = url ? `[\`${c.sha.slice(0, 7)}\`](${url})` : c.sha.slice(0, 7);
    return `- ${scope}${c.description} (${link})`;
  };

  const out = [];
  const breaking = parsed.filter((c) => c.breaking);
  if (breaking.length > 0)
    out.push('### ⚠️ BREAKING CHANGES', ...breaking.map(line), '');

  const known = new Set(SECTIONS.map(([type]) => type));
  for (const [type, title] of [...SECTIONS, ['other', '📌 Other']]) {
    const group = parsed.filter((c) =>
      type === 'other' ? !known.has(c.type) : c.type === type,
    );
    if (group.length > 0) out.push(`### ${title}`, ...group.map(line), '');
  }

  if (previousTag && repoUrl)
    out.push(
      `**Compare**: ${repoUrl}/compare/${previousTag}...${currentTag}`,
      '',
    );
  return out.join('\n');
}

// ─── git / io ───────────────────────────────────────────────

function git(...args) {
  return execFileSync('git', args, {
    encoding: 'utf8',
    maxBuffer: 64 * 1024 * 1024,
  }).trim();
}

function listTags() {
  const raw = git('tag', '--list', 'v*');
  return raw ? raw.split('\n') : [];
}

// Non-merge commits reachable from head but from none of the excluded tags.
function commitsSince(head, excludeTags) {
  const raw = git(
    'log',
    '--no-merges',
    '--format=%H%x1f%s%x1f%b%x1f%an%x1e',
    head,
    ...excludeTags.map((t) => `^${t}`),
  );
  return raw
    .split('\x1e')
    .map((r) => r.trim())
    .filter(Boolean)
    .map((r) => {
      const [sha, subject, body, author] = r.split('\x1f');
      return { sha, subject, body: body ?? '', author };
    });
}

function isAncestor(a, b) {
  try {
    execFileSync('git', ['merge-base', '--is-ancestor', a, b], {
      stdio: 'ignore',
    });
    return true;
  } catch {
    return false;
  }
}

// The stable tag whose history already contains base, or null. (ancestorFn injected for tests)
export function alreadyReleasedIn(base, stables, ancestorFn) {
  const latest = stables.at(-1)?.tag;
  if (!latest) return null;
  return ancestorFn(base, latest) ? latest : null;
}

// Non-merge commits only on main with no equivalent patch in base. Cherry-picked commits are excluded.
export function mainOnlyCommits(mainRef, base, run = git) {
  const raw = run(
    'log',
    '--no-merges',
    '--cherry-pick',
    '--left-only',
    '--format=%H%x1f%s%x1e',
    `${mainRef}...${base}`,
  );
  return raw
    .split('\x1e')
    .map((r) => r.trim())
    .filter(Boolean)
    .map((r) => {
      const [sha, subject] = r.split('\x1f');
      return { sha, subject };
    })
    .filter((c) => !isReleaseCommit(c.subject));
}

function repoUrl() {
  const { GITHUB_SERVER_URL, GITHUB_REPOSITORY } = process.env;
  return GITHUB_SERVER_URL && GITHUB_REPOSITORY
    ? `${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}`
    : null;
}

function writeNotes(name, content) {
  const dir = process.env.RUNNER_TEMP ?? tmpdir();
  const file = join(dir, `${name}.md`);
  writeFileSync(file, content);
  return file;
}

function emit(outputs) {
  const lines = Object.entries(outputs).map(([k, v]) => `${k}=${v}`);
  if (process.env.GITHUB_OUTPUT)
    appendFileSync(process.env.GITHUB_OUTPUT, `${lines.join('\n')}\n`);
  console.log(lines.join('\n'));
}

function hasFlag(args, name) {
  return args.includes(name);
}

function argValue(args, name, fallback) {
  const i = args.indexOf(name);
  return i >= 0 && args[i + 1] ? args[i + 1] : fallback;
}

// ─── commands ───────────────────────────────────────────────

function cmdCanary() {
  const tags = listTags();
  const { stables, canaries } = classifyTags(tags);
  const headTags = git('tag', '--points-at', 'HEAD')
    .split('\n')
    .filter(Boolean);
  const existing = headTags.find((t) => CANARY_RE.test(t));
  if (existing) {
    emit({
      skip: 'true',
      deploy: 'true',
      tag: existing,
      version: existing.slice(1),
    });
    return;
  }

  const commits = tags.length > 0 ? commitsSince('HEAD', tags) : [];
  if (isNonDeployOnly(commits)) {
    console.log(
      '::notice::Only docs / ci commits changed — skipping canary and sandbox deploy',
    );
    emit({ skip: 'true', deploy: 'false', tag: '' });
    return;
  }

  const version = formatVersion(nextCanaryVersion(stables, canaries));
  const previousTag =
    canaries.length > 0
      ? canaries[canaries.length - 1].tag
      : stables.at(-1)?.tag;
  const notes =
    tags.length > 0
      ? renderNotes(commits, {
          repoUrl: repoUrl(),
          previousTag,
          currentTag: `v${version}`,
        })
      : INITIAL_NOTES;
  emit({
    skip: 'false',
    deploy: 'true',
    version,
    tag: `v${version}`,
    notes_file: writeNotes(`v${version}`, notes),
  });
}

function cmdStable(args) {
  const kind = argValue(args, '--bump', 'patch');
  const mainRef = argValue(args, '--main', 'origin/main');
  const { stables, canaries } = classifyTags(listTags());

  const base = argValue(args, '--base', canaries.at(-1)?.tag);
  if (!canaries.some((entry) => entry.tag === base))
    throw new Error(
      'Choose an existing canary tag from a successful Sandbox Release.',
    );

  // Re-run idempotency: base already in the latest stable = an earlier run finished the tag / main push.
  // Continuing would publish the next version from the same code, so stop.
  const released = alreadyReleasedIn(base, stables, isAncestor);
  if (released) {
    console.log(
      `::warning::${base} is already part of ${released} — skipping a duplicate release. If the GitHub Release is missing, create it for ${released} manually; if the deploy failed, re-run the failed jobs of the original run.`,
    );
    emit({ skip: 'true' });
    return;
  }

  // Hotfix commits only on main and missing from base would be lost by the force push → block.
  const orphan = mainOnlyCommits(mainRef, base);
  if (orphan.length > 0) {
    const list = orphan
      .map((c) => `  ${c.sha.slice(0, 7)} ${c.subject}`)
      .join('\n');
    if (hasFlag(args, '--skip-main-check')) {
      console.log(
        `::warning::Skipping the main-only commit check — these commits will disappear from main with the force push:%0A${list.replaceAll('\n', '%0A')}`,
      );
    } else {
      throw new Error(
        `Commits only on main are missing from ${base}:\n${list}\n` +
          `(1) If main has not been back-merged yet, merge main → develop and re-run. ` +
          `(2) If the back-merge is done and this still fails, the latest canary predates it — run Sandbox Release on develop manually to cut a new canary, then re-run. ` +
          `skip_main_check removes these (hotfix) commits from main / prod, so use it only when losing them is fine.`,
      );
    }
  }

  if (
    stables.length > 0 &&
    isNonDeployOnly(
      commitsSince(
        base,
        stables.map((s) => s.tag),
      ),
    )
  ) {
    console.log(
      `::notice::Only docs / ci commits up to ${base} — skipping the prod release`,
    );
    emit({ skip: 'true' });
    return;
  }

  const version = formatVersion(bump(latestStableVersion(stables), kind));
  const notes =
    stables.length > 0
      ? renderNotes(
          commitsSince(
            base,
            stables.map((s) => s.tag),
          ),
          {
            repoUrl: repoUrl(),
            previousTag: stables.at(-1)?.tag,
            currentTag: `v${version}`,
          },
        )
      : INITIAL_NOTES;
  emit({
    skip: 'false',
    version,
    tag: `v${version}`,
    base,
    base_sha: git('rev-parse', `${base}^{commit}`),
    // Clean up only canaries up to base — newer ones (unreleased, running on sandbox) stay
    canary_tags: canariesUpTo(canaries, base)
      .map((c) => c.tag)
      .join(' '),
    notes_file: writeNotes(`v${version}`, notes),
  });
}

function cmdHotfix() {
  const tags = listTags();
  const { stables, canaries } = classifyTags(tags);
  const headTags = git('tag', '--points-at', 'HEAD')
    .split('\n')
    .filter(Boolean);
  if (headTags.some((t) => STABLE_RE.test(t))) {
    emit({ skip: 'true' });
    return;
  }

  const hotfix = bump(latestStableVersion(stables), 'patch');
  const version = formatVersion(hotfix);
  const notes =
    stables.length > 0
      ? renderNotes(
          commitsSince(
            'HEAD',
            stables.map((s) => s.tag),
          ),
          {
            repoUrl: repoUrl(),
            previousTag: stables.at(-1)?.tag,
            currentTag: `v${version}`,
          },
        )
      : INITIAL_NOTES;

  // In-flight canaries (X.Y.Z-canary.N) clash with hotfix X.Y.Z → re-tag only the latest one past the hotfix.
  const latestCanary = canaries.at(-1);
  emit({
    skip: 'false',
    version,
    tag: `v${version}`,
    notes_file: writeNotes(`v${version}`, notes),
    canary_latest: latestCanary?.tag ?? '',
    canary_retag: latestCanary
      ? `v${formatVersion({ ...bump(hotfix, 'patch'), canary: 1 })}`
      : '',
    canary_tags: canaries.map((c) => c.tag).join(' '),
  });
}

// Default targets = every app in the monorepo (apps/*/package.json) — apps ship together under one tag.
export function appPackageFiles(root = 'apps') {
  if (!existsSync(root)) return [];
  return readdirSync(root, { withFileTypes: true })
    .filter((d) => d.isDirectory())
    .map((d) => join(root, d.name, 'package.json'))
    .filter((file) => existsSync(file))
    .sort();
}

// package.json: keep key order when `version` exists, otherwise insert it right after `name`.
export function setPackageJsonVersion(text, version) {
  const pkg = JSON.parse(text);
  let next;
  if (Object.hasOwn(pkg, 'version')) {
    next = { ...pkg, version };
  } else {
    const { name, ...rest } = pkg;
    next = { name, version, ...rest };
  }
  return { text: `${JSON.stringify(next, null, 2)}\n`, name: pkg.name ?? null };
}

// package-lock.json: root version + the root package entry (packages[""]).
export function setPackageLockVersion(text, version) {
  const lock = JSON.parse(text);
  if (Object.hasOwn(lock, 'version')) lock.version = version;
  if (lock.packages?.['']) lock.packages[''].version = version;
  return { text: `${JSON.stringify(lock, null, 2)}\n`, name: null };
}

// pyproject.toml [project] / Cargo.toml [package]: replace `version = "..."` inside that table only.
export function setTomlTableVersion(text, table, version) {
  const lines = text.split('\n');
  const header = lines.findIndex((l) => l.trim() === `[${table}]`);
  if (header < 0) throw new Error(`[${table}] table not found`);
  let name = null;
  let replaced = false;
  for (let i = header + 1; i < lines.length; i++) {
    if (/^\s*\[/.test(lines[i])) break;
    const nameMatch = /^\s*name\s*=\s*"([^"]*)"/.exec(lines[i]);
    if (nameMatch) name = nameMatch[1];
    if (!replaced && /^\s*version\s*=\s*"[^"]*"/.test(lines[i])) {
      lines[i] = lines[i].replace(/"[^"]*"/, `"${version}"`);
      replaced = true;
    }
  }
  if (!replaced) throw new Error(`[${table}] has no static version`);
  return { text: lines.join('\n'), name };
}

// uv.lock / Cargo.lock: update `version` of the [[package]] entries named in `names`
// (the workspace packages whose manifests were bumped in the same call).
export function setLockPackageVersions(text, names, version) {
  const wanted = new Set([...names].map(normalizeName));
  let count = 0;
  const next = text
    .split(/(?=^\[\[package\]\]$)/m)
    .map((block) => {
      const name = /^name = "([^"]*)"$/m.exec(block)?.[1];
      if (!name || !wanted.has(normalizeName(name))) return block;
      count++;
      return block.replace(/^version = "[^"]*"$/m, `version = "${version}"`);
    })
    .join('');
  return { text: next, count };
}

function normalizeName(name) {
  return name.toLowerCase().replace(/[-_.]+/g, '-');
}

const LOCKFILES = new Set(['uv.lock', 'Cargo.lock']);

function updateManifest(file, version) {
  const text = readFileSync(file, 'utf8');
  switch (basename(file)) {
    case 'package.json':
      return setPackageJsonVersion(text, version);
    case 'package-lock.json':
      return setPackageLockVersion(text, version);
    case 'pyproject.toml':
      return setTomlTableVersion(text, 'project', version);
    case 'Cargo.toml':
      return setTomlTableVersion(text, 'package', version);
    default:
      throw new Error(`unsupported version file: ${file}`);
  }
}

function cmdSetVersion(args) {
  const [version, ...given] = args;
  if (!/^\d+\.\d+\.\d+$/.test(version ?? ''))
    throw new Error(`invalid version: ${version}`);
  const files = given.length > 0 ? given : appPackageFiles();
  if (files.length === 0)
    throw new Error('no version files (apps/*/package.json missing)');
  const missing = files.filter((f) => !existsSync(f));
  if (missing.length > 0)
    throw new Error(`version file not found: ${missing.join(', ')}`);

  // Manifests first — their package names decide which lockfile entries to bump.
  const names = new Set();
  for (const file of files.filter((f) => !LOCKFILES.has(basename(f)))) {
    const { text, name } = updateManifest(file, version);
    writeFileSync(file, text);
    if (name) names.add(name);
  }
  for (const file of files.filter((f) => LOCKFILES.has(basename(f)))) {
    const { text, count } = setLockPackageVersions(
      readFileSync(file, 'utf8'),
      names,
      version,
    );
    if (count === 0)
      throw new Error(`${file}: no workspace package entry to update`);
    writeFileSync(file, text);
  }
  console.log(`version ${version} → ${files.join(' ')}`);
}

function main() {
  const [cmd, ...args] = process.argv.slice(2);
  const commands = {
    canary: cmdCanary,
    stable: cmdStable,
    hotfix: cmdHotfix,
    'set-version': cmdSetVersion,
  };
  const run = commands[cmd];
  if (!run)
    throw new Error(`usage: release.mjs <${Object.keys(commands).join('|')}>`);
  run(args);
}

if (isMainModule(import.meta.url)) {
  try {
    main();
  } catch (err) {
    console.error(`❌ ${err.message}`);
    process.exit(1);
  }
}
