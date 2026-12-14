import api, { invokeRemote, route } from '@forge/api';
import { kvs } from '@forge/kvs';
import Resolver from '@forge/resolver';
import { ingestReleaseSignals } from '../connector/ingest';

const resolver = new Resolver();

export interface SeededIssueSummary {
  key: string;
  scenario: string;
  browseUrl: string;
  reused: boolean;
}

export interface DemoSeedSummary {
  createdIssues: SeededIssueSummary[];
  graphIngested: boolean;
  graphMessage: string;
  pinnedIssueKey: string;
  pinnedIssueSummary: string;
  pinnedIssueUrl: string;
  primaryIssueKey: string;
  primaryIssueUrl: string;
  rovoAvailable: boolean;
}

interface EnsureIssueOptions {
  projectKey: string;
  siteBaseUrl: string;
  tag: string;
  summary: string;
  description: string;
  preferredIssueType: string;
  preferredPriority?: string;
  markDone?: boolean;
}

function makeBrowseUrl(siteBaseUrl: string, key: string): string {
  const cleanSite = siteBaseUrl.replace(/\/+$/, '');
  return cleanSite ? `${cleanSite}/browse/${key}` : `/browse/${key}`;
}

async function findExistingByLabel(projectKey: string, label: string): Promise<string | null> {
  const jql = `project = "${projectKey}" AND labels = "${label}" ORDER BY created ASC`;
  const res = await api.asUser().requestJira(
    route`/rest/api/3/search/jql?jql=${jql}&maxResults=1&fields=summary`,
    { headers: { Accept: 'application/json' } },
  );
  if (!res.ok) {
    return null;
  }
  const data = (await res.json()) as { issues?: Array<{ key: string }> };
  return data.issues?.[0]?.key ?? null;
}

async function detectRovoAssignable(projectKey: string): Promise<boolean> {
  try {
    const res = await api.asUser().requestJira(
      route`/rest/api/3/user/assignable/search?project=${projectKey}&query=Release`,
      { headers: { Accept: 'application/json' } },
    );
    if (!res.ok) {
      return false;
    }
    const users = (await res.json()) as Array<{ accountType?: string; displayName?: string }>;
    return users.some(
      (u) =>
        (u.accountType === 'app' || (u.displayName ?? '').toLowerCase().includes('release')) &&
        (u.displayName ?? '').toLowerCase().includes('release'),
    );
  } catch {
    return false;
  }
}

async function transitionToDone(issueKey: string): Promise<void> {
  const transRes = await api.asUser().requestJira(route`/rest/api/3/issue/${issueKey}/transitions`, {
    headers: { Accept: 'application/json' },
  });
  if (!transRes.ok) {
    return;
  }
  const data = (await transRes.json()) as {
    transitions?: Array<{ id: string; name?: string }>;
  };
  const doneTransition = data.transitions?.find((t) =>
    ['done', 'resolved', 'closed'].includes((t.name ?? '').toLowerCase()),
  );
  if (!doneTransition) {
    return;
  }
  await api.asUser().requestJira(route`/rest/api/3/issue/${issueKey}/transitions`, {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify({ transition: { id: doneTransition.id } }),
  });
}

async function ensureJiraIssue(
  opts: EnsureIssueOptions,
): Promise<{ key: string; browseUrl: string; reused: boolean }> {
  const existingKey = await findExistingByLabel(opts.projectKey, opts.tag);
  if (existingKey) {
    return {
      key: existingKey,
      browseUrl: makeBrowseUrl(opts.siteBaseUrl, existingKey),
      reused: true,
    };
  }

  const issueTypes = opts.preferredIssueType === 'Task' ? ['Task'] : [opts.preferredIssueType, 'Task'];
  const priorities = opts.preferredPriority
    ? opts.preferredPriority === 'Highest'
      ? ['Highest', 'High', undefined]
      : [opts.preferredPriority, undefined]
    : [undefined];

  let lastStatus = 0;
  let lastErrorText = '';

  for (const issueType of issueTypes) {
    for (const priority of priorities) {
      const fields: Record<string, unknown> = {
        project: { key: opts.projectKey },
        summary: opts.summary,
        issuetype: { name: issueType },
        labels: ['release-gate-demo', opts.tag],
        description: {
          type: 'doc',
          version: 1,
          content: [{ type: 'paragraph', content: [{ type: 'text', text: opts.description }] }],
        },
      };
      if (priority) {
        fields.priority = { name: priority };
      }

      const res = await api.asUser().requestJira(route`/rest/api/3/issue`, {
        method: 'POST',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
        body: JSON.stringify({ fields }),
      });

      if (res.ok) {
        const created = (await res.json()) as { key: string };
        if (opts.markDone) {
          await transitionToDone(created.key);
        }
        return {
          key: created.key,
          browseUrl: makeBrowseUrl(opts.siteBaseUrl, created.key),
          reused: false,
        };
      }
      lastStatus = res.status;
      lastErrorText = await res.text();
      if (res.status !== 400) {
        break;
      }
    }
  }

  throw new Error(
    `Failed to create demo issue (${opts.tag}) in project ${opts.projectKey}: ${lastStatus} ${lastErrorText}`,
  );
}

async function ensureIssueLink(inwardKey: string, outwardKey: string): Promise<void> {
  const parentRes = await api.asUser().requestJira(
    route`/rest/api/3/issue/${inwardKey}?fields=issuelinks`,
    { headers: { Accept: 'application/json' } },
  );
  if (parentRes.ok) {
    const parentData = (await parentRes.json()) as {
      fields?: {
        issuelinks?: Array<{ inwardIssue?: { key?: string }; outwardIssue?: { key?: string } }>;
      };
    };
    const alreadyLinked = (parentData.fields?.issuelinks ?? []).some(
      (link) => link.outwardIssue?.key === outwardKey || link.inwardIssue?.key === outwardKey,
    );
    if (alreadyLinked) {
      return;
    }
  }

  await api.asUser().requestJira(route`/rest/api/3/issueLink`, {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify({
      type: { name: 'Relates' },
      inwardIssue: { key: inwardKey },
      outwardIssue: { key: outwardKey },
    }),
  });
}

resolver.define('checkRovoStatus', async (req): Promise<{ rovoAvailable: boolean }> => {
  const projectKey = String(req.payload?.projectKey ?? 'REL').trim().toUpperCase() || 'REL';
  return { rovoAvailable: await detectRovoAssignable(projectKey) };
});

/**
 * Idempotently seeds the 4 core demo releases (2.3 Clean, 2.4 Risky, 2.5 Blocked,
 * 2.6 No Eval) plus their child blockers/bugs and historical INC-77, and checks whether
 * @ReleaseGate is assignable in Jira on the current site.
 */
resolver.define('seedDemoScenario', async (req): Promise<DemoSeedSummary> => {
  const projectKey = String(req.payload?.projectKey ?? 'REL').trim().toUpperCase() || 'REL';
  const siteBaseUrl = String(req.payload?.siteBaseUrl ?? '').trim().replace(/\/+$/, '');

  const pinnedSummary = '[PINNED] Try me: assign this to Release Gate — Release 2.5 (Blocked NO-GO)';
  const [rRisky, rBlocked, rClean, rNoEval] = await Promise.all([
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-2-4-risky',
      summary: '[Demo] Release 2.4 — Risky + Graph Catch INC-77 (RISKY with Confluence eval)',
      description:
        'Demo Release 2.4. Contains 2 open High bugs and graph-linked INC-77 when Confluence eval is seeded.',
      preferredIssueType: 'Epic',
      preferredPriority: 'High',
    }),
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-2-5-blocked',
      summary: pinnedSummary,
      description:
        'Pinned Quick-Start release (Release 2.5): assign this issue to @ReleaseGate to receive your first cited NO-GO verdict within 60 seconds.',
      preferredIssueType: 'Epic',
      preferredPriority: 'Highest',
    }),
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-2-3-clean',
      summary: '[Demo] Release 2.3 — Clean Candidate (GO)',
      description: 'Release 2.3 with all linked work Done and fresh passing evaluation.',
      preferredIssueType: 'Epic',
      preferredPriority: 'Medium',
    }),
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-2-6-no-eval',
      summary: '[Demo] Release 2.6 — Missing Eval Report (INSUFFICIENT EVIDENCE)',
      description: 'Release 2.6 with linked work items but no evaluation report.',
      preferredIssueType: 'Epic',
      preferredPriority: 'Medium',
    }),
  ]);

  // Seed & idempotently link child bugs/tasks + historical INC-77 (INC-77 stays unlinked from 2.4)
  const [high1, high2, blocker1, cleanDone, noEvalTask] = await Promise.all([
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-app-412',
      summary: 'APP-412: Retry jitter missing under burst load',
      description: 'Open High bug linked to Release 2.4.',
      preferredIssueType: 'Bug',
      preferredPriority: 'High',
    }),
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-app-418',
      summary: 'APP-418: Cache key collision on tenant switch',
      description: 'Second open High bug linked to Release 2.4.',
      preferredIssueType: 'Bug',
      preferredPriority: 'High',
    }),
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-blk-250',
      summary: 'Checkout payment idempotency key collision under retry',
      description: 'Open Highest/Blocker bug preventing Release 2.5.',
      preferredIssueType: 'Bug',
      preferredPriority: 'Highest',
    }),
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-clean-2301',
      summary: 'Release 2.3 verification checklist complete',
      description: 'Completed work item linked to Release 2.3.',
      preferredIssueType: 'Task',
      markDone: true,
    }),
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-noeval-2601',
      summary: 'Billing migration telemetry task',
      description: 'Completed task linked to Release 2.6 (intentionally missing eval report).',
      preferredIssueType: 'Task',
      markDone: true,
    }),
    ensureJiraIssue({
      projectKey,
      siteBaseUrl,
      tag: 'rg-demo-inc-77',
      summary: 'INC-77: Gateway latency spike on shared payment service',
      description: 'Historical incident resolved 6 days ago (surfaced via two-hop Confluence/Graph discovery).',
      preferredIssueType: 'Incident',
      preferredPriority: 'High',
      markDone: true,
    }),
  ]);

  await Promise.all([
    ensureIssueLink(rRisky.key, high1.key),
    ensureIssueLink(rRisky.key, high2.key),
    ensureIssueLink(rBlocked.key, blocker1.key),
    ensureIssueLink(rClean.key, cleanDone.key),
    ensureIssueLink(rNoEval.key, noEvalTask.key),
  ]);

  const createdIssues: SeededIssueSummary[] = [
    { key: rRisky.key, scenario: 'Release 2.4 (2 High bugs / RISKY with Confluence eval)', browseUrl: rRisky.browseUrl, reused: rRisky.reused },
    { key: rBlocked.key, scenario: 'Release 2.5 (Open Highest/Blocker / immediate NO-GO)', browseUrl: rBlocked.browseUrl, reused: rBlocked.reused },
    { key: rClean.key, scenario: 'Release 2.3 (All Done / GO with Confluence eval)', browseUrl: rClean.browseUrl, reused: rClean.reused },
    { key: rNoEval.key, scenario: 'Release 2.6 (Missing Eval / immediate INSUFFICIENT EVIDENCE)', browseUrl: rNoEval.browseUrl, reused: rNoEval.reused },
  ];

  const connectionId = await kvs.get<string>('rg_active_connection_id');
  let graphIngested = false;
  let graphMessage = 'Teamwork Graph connector optional; Jira + Confluence page discovery active.';

  if (connectionId) {
    const ingestRes = await ingestReleaseSignals({
      connectionId,
      siteUrl: siteBaseUrl || 'https://demo.atlassian.net',
      repositoryExternalId: 'repo-release-gate-core',
      releaseIssueKey: rBlocked.key,
      deployment: {
        externalId: `deploy-${rBlocked.key.toLowerCase()}-staging`,
        displayName: `Staging Deploy (${rBlocked.key})`,
        environment: 'staging',
        state: 'successful',
        url: 'https://ci.example.com/deployments/482',
        updatedAt: new Date().toISOString(),
      },
      aiEvalReport: {
        externalId: `eval-${rBlocked.key.toLowerCase()}-nightly`,
        title: `AI Eval Suite (${rBlocked.key})`,
        passRate: 72,
        safetyPassRate: 100,
        url: 'https://evals.example.com/runs/482',
        updatedAt: new Date().toISOString(),
      },
    });
    graphIngested = ingestRes.success;
    graphMessage = ingestRes.message;
  }

  if (!rBlocked.reused) {
    await api.asUser().requestJira(route`/rest/api/3/issue/${rBlocked.key}/comment`, {
      method: 'POST',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({
        body: {
          type: 'doc',
          version: 1,
          content: [
            {
              type: 'paragraph',
              content: [
                {
                  type: 'text',
                  text: 'Try me: Assign this issue to @ReleaseGate (or open Project Sidebar -> Release Gate -> Run Direct Release Gate Check) to generate your first cited Evidence Brief.',
                },
              ],
            },
          ],
        },
      }),
    });
  }

  const rovoAvailable = await detectRovoAssignable(projectKey);
  return {
    createdIssues,
    graphIngested,
    graphMessage,
    pinnedIssueKey: rBlocked.key,
    pinnedIssueSummary: pinnedSummary,
    pinnedIssueUrl: rBlocked.browseUrl,
    primaryIssueKey: rBlocked.key,
    primaryIssueUrl: rBlocked.browseUrl,
    rovoAvailable,
  };
});

/**
 * Fallback evaluator when Rovo agent assignment is disabled on a site:
 * invokes the FIT-authenticated remote backend directly as the current user.
 */
resolver.define('evaluateFallback', async (req): Promise<Record<string, unknown>> => {
  const issueKey = String(req.payload?.issueKey ?? '').trim().toUpperCase();
  if (!issueKey) {
    throw new Error('Please enter a valid Jira issue key (e.g., REL-101).');
  }

  const res = await invokeRemote('release-gate-remote', {
    path: '/api/v1/evaluate',
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ issue_key: issueKey, post_comment: true }),
  });

  if (!res.ok) {
    const errText = await res.text();
    throw new Error(`Remote Release Gate evaluation failed (${res.status}): ${errText}`);
  }

  return (await res.json()) as Record<string, unknown>;
});

export const demoResolver = resolver.getDefinitions();
