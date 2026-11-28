#!/usr/bin/env node
// Keeps the commit list block in the PR body up to date (pr-automation.yml).
//
// usage: node pr-body.mjs <commits.json> <body.md>  → updated body on stdout
//        node pr-body.mjs title <commits.json>       → new PR title (empty when unchanged; env PR_TITLE / HEAD_REF)
//   commits.json = `gh api --paginate --slurp repos/{repo}/pulls/{n}/commits` (array of page arrays)
//   Only the text between COMMITS_START and COMMITS_END is replaced. Without markers the Changes section
//   is replaced; without that section the block is prepended to the body.
//   Commits = grouped by conventional type, each line links to the PR commits tab.
//   `path.md` = converted to a blob link pinned to the head commit (linkifyMdPaths, env REPO_URL / HEAD_SHA).
//   "Why PR?" checkboxes = items matching the commit types get checked (WHY_BOXES).
//   Text above "# What is this PR?" (commit body of a single-commit PR) = moved below the heading (moveLeadingSummary).

import { readFileSync } from 'node:fs';

import {
  isMainModule,
  isReleaseCommit,
  NON_DEPLOY_TYPES,
  parseCommit,
  renderNotes,
} from './release.mjs';

export const COMMITS_START =
  '<!-- commits:start (auto-generated — this block is overwritten on every push) -->';
export const COMMITS_END = '<!-- commits:end -->';

export function toCommits(pages) {
  return pages
    .flat()
    .filter((c) => (c.parents ?? []).length < 2)
    .map((c) => {
      const [subject, ...rest] = c.commit.message.split('\n');
      return {
        sha: c.sha,
        subject,
        body: rest.join('\n'),
        author: c.commit.author?.name ?? '',
      };
    });
}

export function renderCommitBlock(commits, prUrl) {
  const notes = renderNotes(commits, {
    repoUrl: null,
    previousTag: null,
    commitUrl: prUrl ? (sha) => `${prUrl}/commits/${sha}` : undefined,
  });
  // Demote release-note h3 to h4 to fit under the PR body's ## Changes
  const body = notes.replace(/^### /gm, '#### ').trimEnd();
  return `${COMMITS_START}\n**${commits.length} ${commits.length === 1 ? 'commit' : 'commits'}**\n\n${body}\n${COMMITS_END}`;
}

// Lost markers: for a single-commit PR GitHub fills the body from the commit message, dropping the
// template comments (markers).
const CHANGES_HEADING_RE = /^## Changes[ \t]*$/m;

function replaceChangesSection(body, block) {
  const heading = CHANGES_HEADING_RE.exec(body);
  if (!heading) return null;
  const sectionStart = heading.index + heading[0].length;
  const next = body.slice(sectionStart).search(/^## /m);
  const rest = next === -1 ? '' : body.slice(sectionStart + next);
  return `${body.slice(0, sectionStart)}\n\n${block}\n${rest ? `\n${rest}` : ''}`;
}

export function upsertCommitBlock(prBody, block) {
  const body = prBody ?? '';
  const start = body.indexOf(COMMITS_START.slice(0, 20));
  const end = body.indexOf(COMMITS_END);
  if (start >= 0 && end > start) {
    const heading = CHANGES_HEADING_RE.exec(body);
    // Block prepended by an earlier run → move it into the Changes section
    if (heading && start < heading.index) {
      const stripped =
        `${body.slice(0, start)}${body.slice(end + COMMITS_END.length)}`.replace(
          /^\s+/,
          '',
        );
      return replaceChangesSection(stripped, block);
    }
    return `${body.slice(0, start)}${block}${body.slice(end + COMMITS_END.length)}`;
  }
  return (
    replaceChangesSection(body, block) ?? `${block}\n\n${body}`.trimEnd() + '\n'
  );
}

// Single-commit PR: GitHub puts the commit body (lines after the subject) above the template → move it
// below "# What is this PR?", after the template guide comments (<!-- -->). A prepended commit block
// belongs to upsertCommitBlock and is left alone.
const WHAT_HEADING_RE = /^# What is this PR\?[ \t]*\r?$/m;

export function moveLeadingSummary(prBody) {
  const heading = WHAT_HEADING_RE.exec(prBody);
  if (!heading) return prBody;
  const leading = prBody.slice(0, heading.index).trim();
  if (!leading || leading.includes(COMMITS_START.slice(0, 20))) return prBody;
  const afterHeading = prBody.slice(heading.index + heading[0].length);
  const guide = /^(?:\s*<!--[\s\S]*?-->)*/.exec(afterHeading)[0];
  const rest = afterHeading.slice(guide.length).replace(/^\s+/, '');
  return `${heading[0]}${guide}\n\n${leading}\n${rest ? `\n${rest}` : ''}`;
}

// "Why PR?" checkboxes (PR template) — check items matching the commits' conventional types (never uncheck).
// No change when the template lacks the line.
export const WHY_BOXES = [
  ['New feature', (c) => c.type === 'feat'],
  ['Refactoring', (c) => c.type === 'refactor' || c.type === 'perf'],
  ['Bug fix', (c) => c.type === 'fix'],
  ['Documentation', (c) => c.type === 'docs'],
  [
    'Build, package manager, or dependency update',
    (c) => c.type === 'build' || c.type === 'ci',
  ],
  ['Code style', (c) => c.type === 'style'],
  ['Tests', (c) => c.type === 'test'],
  ['UI change', (c) => c.scope === 'ui'],
];

export function checkWhyBoxes(prBody, commits) {
  const parsed = commits
    .filter((c) => !isReleaseCommit(c.subject))
    .map(parseCommit);
  const wanted = WHY_BOXES.filter(([, match]) => parsed.some(match)).map(
    ([label]) => label,
  );
  return prBody.replace(
    /^([-*] )\[ \]( (.+))$/gm,
    (line, bullet, rest, label) =>
      wanted.some((w) => label.trim().startsWith(w))
        ? `${bullet}[x]${rest}`
        : line,
  );
}

// `repo/relative/path.md` (backticks) in the body → blob link pinned to the head commit (PR bodies do not
// resolve relative links). Branch links break once the branch is deleted, so pin the sha; re-runs only
// refresh the sha. Code fences and placeholder paths like <id> are left alone.
const MD_PATH = String.raw`[\w.-]+(?:/[\w.-]+)*\.md`;

export function linkifyMdPaths(prBody, repoUrl, ref) {
  if (!repoUrl || !ref) return prBody;
  const base = repoUrl.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const linked = new RegExp(
    String.raw`\[\`(${MD_PATH})\`\]\(${base}/blob/[^/)\s]+/\1\)`,
    'g',
  );
  const bare = new RegExp(String.raw`(?<!\[)\`(${MD_PATH})\`(?!\]\()`, 'g');
  const link = (_, path) => `[\`${path}\`](${repoUrl}/blob/${ref}/${path})`;
  return prBody
    .split(/(^```[\s\S]*?^```)/m)
    .map((part, i) =>
      i % 2 === 1 ? part : part.replace(linked, link).replace(bare, link),
    )
    .join('');
}

// Managed PR title: "<first commit subject> +<remaining commit count>" (no suffix for one commit).
// Titles written by a person are never overwritten — only these count as managed:
//   - the title equals one of the PR's commit subjects (with or without +N) — earlier auto title / GitHub single-commit default
//   - GitHub's multi-commit default = the branch name (`ci/261121_001-foo` → `Ci/261121 001 foo`)
export function branchDefaultTitle(headRef) {
  const t = (headRef ?? '').replace(/[-_]/g, ' ');
  return t.charAt(0).toUpperCase() + t.slice(1);
}

// Representative commit = first non docs / ci commit (else the first commit).
// On squash-merge the title type becomes the merge commit type, and docs / ci skip release and deploy,
// so any code commit's type should win the title.
export function representativeCommit(commits) {
  return (
    commits.find((c) => !NON_DEPLOY_TYPES.has(parseCommit(c).type)) ??
    commits[0]
  );
}

export function autoTitle(commits) {
  if (commits.length === 0) return null;
  const extra = commits.length - 1;
  return `${representativeCommit(commits).subject}${extra > 0 ? ` +${extra}` : ''}`;
}

export function nextTitle(currentTitle, commits, headRef) {
  const next = autoTitle(commits);
  if (!next || currentTitle === next) return null;
  const base = currentTitle.replace(/ \+\d+$/, '');
  const managed =
    commits.some((c) => c.subject === base) ||
    currentTitle.toLowerCase() === branchDefaultTitle(headRef).toLowerCase();
  return managed ? next : null;
}

function mainTitle(commitsFile) {
  const commits = toCommits(JSON.parse(readFileSync(commitsFile, 'utf8')));
  const next = nextTitle(
    process.env.PR_TITLE ?? '',
    commits,
    process.env.HEAD_REF ?? '',
  );
  process.stdout.write(next ?? '');
}

function main() {
  if (process.argv[2] === 'title') {
    if (!process.argv[3])
      throw new Error('usage: pr-body.mjs title <commits.json>');
    mainTitle(process.argv[3]);
    return;
  }
  const [commitsFile, bodyFile] = process.argv.slice(2);
  if (!commitsFile || !bodyFile)
    throw new Error('usage: pr-body.mjs <commits.json> <body.md>');
  const commits = toCommits(JSON.parse(readFileSync(commitsFile, 'utf8')));
  const prUrl = process.env.PR_URL || null;
  const body = moveLeadingSummary(
    upsertCommitBlock(
      readFileSync(bodyFile, 'utf8'),
      renderCommitBlock(commits, prUrl),
    ),
  );
  const repoUrl = process.env.REPO_URL || null;
  const headSha = process.env.HEAD_SHA || null;
  process.stdout.write(
    linkifyMdPaths(checkWhyBoxes(body, commits), repoUrl, headSha),
  );
}

if (isMainModule(import.meta.url)) {
  try {
    main();
  } catch (err) {
    console.error(`❌ ${err.message}`);
    process.exit(1);
  }
}
