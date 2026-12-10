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
  primaryIssueKey: string;
  primaryIssueUrl: string;
  rovoAvailable: boolean;
}

interface ScenarioSpec {
  tag: string;
  summary: string;
  description: string;
  label: string;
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

/**
 * Idempotently seeds the 4 core demo releases (2.3 Clean, 2.4 Risky, 2.5 Blocked,
 * 2.6 No Eval) plus a pinned starter issue, and optionally syncs Teamwork Graph objects.
 */
resolver.define('seedDemoScenario', async (req): Promise<DemoSeedSummary> => {
  const projectKey = (req.payload?.projectKey as string | undefined) || 'REL';
  const siteBaseUrl = (req.payload?.siteBaseUrl as string | undefined) || '';

  const scenarios: ScenarioSpec[] = [
    {
      tag: 'rg-demo-2-4-risky',
      summary: '[Demo] Release 2.4 — Try me: assign this to Release Gate (RISKY)',
      description:
        'Pinned starter release (Release 2.4). Contains open High bugs and a graph-linked historical incident INC-77. Assign to @ReleaseGate.',
      label: 'Release 2.4 (RISKY + Graph Catch)',
    },
    {
      tag: 'rg-demo-2-5-blocked',
      summary: '[Demo] Release 2.5 — Blocked by Open Blocker (NO-GO)',
      description: 'Release 2.5 with an open Blocker issue. Assign to @ReleaseGate to see NO-GO.',
      label: 'Release 2.5 (NO-GO)',
    },
    {
      tag: 'rg-demo-2-3-clean',
      summary: '[Demo] Release 2.3 — Clean Candidate (GO)',
      description: 'Release 2.3 with all linked work Done and fresh passing evaluation.',
      label: 'Release 2.3 (GO)',
    },
    {
      tag: 'rg-demo-2-6-no-eval',
      summary: '[Demo] Release 2.6 — Missing Eval Report (INSUFFICIENT EVIDENCE)',
      description: 'Release 2.6 with linked work items but no evaluation report.',
      label: 'Release 2.6 (INSUFFICIENT EVIDENCE)',
    },
  ];

  const createdIssues: SeededIssueSummary[] = [];

  for (const item of scenarios) {
    const existingKey = await findExistingByLabel(projectKey, item.tag);
    if (existingKey) {
      const browseUrl = siteBaseUrl ? `${siteBaseUrl}/browse/${existingKey}` : `/browse/${existingKey}`;
      createdIssues.push({ key: existingKey, scenario: item.label, browseUrl, reused: true });
      continue;
    }

    const res = await api.asUser().requestJira(route`/rest/api/3/issue`, {
      method: 'POST',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        fields: {
          project: { key: projectKey },
          summary: item.summary,
          issuetype: { name: 'Task' },
          labels: ['release-gate-demo', item.tag],
          description: {
            type: 'doc',
            version: 1,
            content: [
              {
                type: 'paragraph',
                content: [{ type: 'text', text: item.description }],
              },
            ],
          },
        },
      }),
    });

    if (!res.ok) {
      const bodyText = await res.text();
      throw new Error(`Failed to create demo issue in project ${projectKey}: ${res.status} ${bodyText}`);
    }

    const created = (await res.json()) as { key: string };
    const browseUrl = siteBaseUrl ? `${siteBaseUrl}/browse/${created.key}` : `/browse/${created.key}`;
    createdIssues.push({ key: created.key, scenario: item.label, browseUrl, reused: false });
  }

  const connectionId = await kvs.get<string>('rg_active_connection_id');
  let graphIngested = false;
  let graphMessage = 'Teamwork Graph connector optional; Jira + Confluence page path active.';

  if (connectionId && createdIssues.length > 1) {
    const blockedKey = createdIssues[1].key;
    const ingestRes = await ingestReleaseSignals({
      connectionId,
      siteUrl: siteBaseUrl || 'https://demo.atlassian.net',
      repositoryExternalId: 'repo-release-gate-core',
      releaseIssueKey: blockedKey,
      deployment: {
        externalId: `deploy-${blockedKey.toLowerCase()}-staging`,
        displayName: `Staging Deploy (${blockedKey})`,
        environment: 'staging',
        state: 'successful',
        url: 'https://ci.example.com/deployments/482',
        updatedAt: new Date().toISOString(),
      },
      aiEvalReport: {
        externalId: `eval-${blockedKey.toLowerCase()}-nightly`,
        title: `AI Eval Suite (${blockedKey})`,
        passRate: 72,
        safetyPassRate: 100,
        url: 'https://evals.example.com/runs/482',
        updatedAt: new Date().toISOString(),
      },
    });
    graphIngested = ingestRes.success;
    graphMessage = ingestRes.message;
  }

  const primary = createdIssues[0];
  return {
    createdIssues,
    graphIngested,
    graphMessage,
    primaryIssueKey: primary?.key ?? '',
    primaryIssueUrl: primary?.browseUrl ?? '',
    rovoAvailable: true,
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
