import api, { route } from '@forge/api';
import { kvs } from '@forge/kvs';
import Resolver from '@forge/resolver';
import { ingestReleaseSignals } from '../connector/ingest';

const resolver = new Resolver();

export interface DemoSeedSummary {
  createdIssues: Array<{ key: string; scenario: string; browseUrl: string }>;
  graphIngested: boolean;
  graphMessage: string;
  primaryIssueKey: string;
  primaryIssueUrl: string;
}

/**
 * Seeds three realistic Jira release issues (REL-101 Blocked, REL-102 Clean,
 * REL-103 Missing Evidence) in the active project and pushes corresponding
 * external deployment & AI eval objects into Teamwork Graph when connected.
 */
resolver.define('seedDemoScenario', async (req): Promise<DemoSeedSummary> => {
  const projectKey = (req.payload?.projectKey as string | undefined) || 'REL';
  const siteBaseUrl = (req.payload?.siteBaseUrl as string | undefined) || '';

  const scenarios = [
    {
      summary: '[Demo] Release v2.4.1 — Blocked by P0 & AI Eval Regression',
      description: 'Pre-release check for Checkout v2.4.1. Assign to @ReleaseGate for verification.',
      label: 'Blocked (NO-GO)',
    },
    {
      summary: '[Demo] Release v2.4.2 — Clean Candidate',
      description: 'All tests passing, runbook fresh, staging deploy green.',
      label: 'Clean (GO)',
    },
    {
      summary: '[Demo] Release v2.4.3 — Missing CI & Eval Evidence',
      description: 'Sparse release ticket without linked deployment or eval records.',
      label: 'Missing Data (RISKY)',
    },
  ];

  const createdIssues: Array<{ key: string; scenario: string; browseUrl: string }> = [];

  for (const item of scenarios) {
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
    createdIssues.push({ key: created.key, scenario: item.label, browseUrl });
  }

  const connectionId = await kvs.get<string>('rg_active_connection_id');
  let graphIngested = false;
  let graphMessage = 'Teamwork Graph connection not yet registered; Jira issues seeded.';

  if (connectionId && createdIssues.length > 0) {
    const primaryKey = createdIssues[0].key;
    const ingestRes = await ingestReleaseSignals({
      connectionId,
      siteUrl: siteBaseUrl || 'https://demo.atlassian.net',
      repositoryExternalId: 'repo-release-gate-core',
      releaseIssueKey: primaryKey,
      deployment: {
        externalId: `deploy-${primaryKey.toLowerCase()}-staging`,
        displayName: `Staging Deploy (${primaryKey})`,
        environment: 'staging',
        state: 'successful',
        url: 'https://ci.example.com/deployments/482',
        updatedAt: new Date().toISOString(),
      },
      aiEvalReport: {
        externalId: `eval-${primaryKey.toLowerCase()}-nightly`,
        title: `AI Eval Suite (${primaryKey})`,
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
  };
});

export const demoResolver = resolver.getDefinitions();
