import { graph } from '@forge/teamwork-graph';

export interface ReleaseSignalSeedInput {
  connectionId: string;
  siteUrl: string;
  repositoryExternalId: string;
  releaseIssueKey: string;
  deployment: {
    externalId: string;
    displayName: string;
    environment: 'staging' | 'production';
    state: 'successful' | 'failed' | 'in_progress';
    url: string;
    updatedAt: string;
  };
  aiEvalReport: {
    externalId: string;
    title: string;
    passRate: number;
    safetyPassRate: number;
    url: string;
    updatedAt: string;
    allowedAccountIds?: string[];
  };
}

export interface IngestionResult {
  success: boolean;
  acceptedCount: number;
  rejectedCount: number;
  message: string;
}

/**
 * Builds Teamwork Graph objects for both external staging deployments
 * (atlassian:deployment) and external AI evaluation reports (atlassian:document).
 */
export function buildSignalGraphObjects(input: ReleaseSignalSeedInput): Record<string, unknown>[] {
  const nowSeq = Date.now();
  const aclPrincipals = (input.aiEvalReport.allowedAccountIds ?? []).map((accountId) => ({
    accessType: 'USER',
    id: accountId,
  }));

  const deploymentObj: Record<string, unknown> = {
    schemaVersion: '2.0',
    id: input.deployment.externalId,
    updateSequenceNumber: nowSeq,
    displayName: input.deployment.displayName,
    description: `${input.deployment.environment} deployment for ${input.releaseIssueKey} (${input.deployment.state})`,
    url: input.deployment.url,
    type: 'atlassian:deployment',
    containerKey: {
      type: 'atlassian:repository',
      value: input.repositoryExternalId,
    },
    'atlassian:deployment': {
      state: input.deployment.state,
      environment: {
        category: input.deployment.environment,
        displayName: input.deployment.environment,
      },
      lastUpdated: input.deployment.updatedAt,
    },
    associations: [
      {
        associationType: 'issueIdOrKeys',
        values: [input.releaseIssueKey],
      },
    ],
  };

  const evalDocumentObj: Record<string, unknown> = {
    schemaVersion: '2.0',
    id: input.aiEvalReport.externalId,
    updateSequenceNumber: nowSeq,
    displayName: input.aiEvalReport.title,
    url: input.aiEvalReport.url,
    type: 'atlassian:document',
    'atlassian:document': {
      type: {
        category: 'report',
        iconUrl: `${input.siteUrl}/favicon.ico`,
      },
      content: {
        mimeType: 'text/plain',
        text: `AI Eval Report for ${input.releaseIssueKey}: overall pass rate ${input.aiEvalReport.passRate}%, safety pass rate ${input.aiEvalReport.safetyPassRate}%.`,
      },
      lastUpdated: input.aiEvalReport.updatedAt,
    },
    permissions: aclPrincipals.length > 0 ? [{ accessControls: [{ principals: aclPrincipals }] }] : undefined,
    associations: [
      {
        associationType: 'issueIdOrKeys',
        values: [input.releaseIssueKey],
      },
    ],
  };

  if (evalDocumentObj.permissions === undefined) {
    delete evalDocumentObj.permissions;
  }

  return [deploymentObj, evalDocumentObj];
}

/**
 * Ingests external deployment + AI eval objects into Teamwork Graph
 * and fails visibly if any items are rejected.
 */
export async function ingestReleaseSignals(input: ReleaseSignalSeedInput): Promise<IngestionResult> {
  const objects = buildSignalGraphObjects(input);
  const response = await graph.setObjects({
    connectionId: input.connectionId,
    objects,
  });

  const acceptedCount = response.results?.accepted?.length ?? 0;
  const rejected = response.results?.rejected ?? [];

  if (!response.success || rejected.length > 0) {
    console.error('Teamwork Graph object ingestion failed', {
      connectionId: input.connectionId,
      acceptedCount,
      rejectedCount: rejected.length,
      rejected,
    });
    return {
      success: false,
      acceptedCount,
      rejectedCount: rejected.length,
      message: `Ingestion partially or fully failed (${rejected.length} rejected).`,
    };
  }

  return {
    success: true,
    acceptedCount,
    rejectedCount: 0,
    message: `Ingested ${acceptedCount} Teamwork Graph objects for ${input.releaseIssueKey}.`,
  };
}

/**
 * Scheduled/manual graph:connector ingestion trigger entrypoint.
 */
export async function runIngestion(event: { connectionId?: string }): Promise<IngestionResult> {
  if (!event.connectionId) {
    return {
      success: false,
      acceptedCount: 0,
      rejectedCount: 0,
      message: 'No connectionId supplied to runIngestion trigger.',
    };
  }

  return ingestReleaseSignals({
    connectionId: event.connectionId,
    siteUrl: 'https://demo.atlassian.net',
    repositoryExternalId: 'repo-release-gate-core',
    releaseIssueKey: 'REL-101',
    deployment: {
      externalId: 'deploy-rel-101-staging',
      displayName: 'Staging Deploy #482 (REL-101)',
      environment: 'staging',
      state: 'successful',
      url: 'https://ci.example.com/deployments/482',
      updatedAt: new Date().toISOString(),
    },
    aiEvalReport: {
      externalId: 'eval-rel-101-nightly',
      title: 'AI Eval Suite — v2.4.1 Candidate',
      passRate: 72,
      safetyPassRate: 100,
      url: 'https://evals.example.com/runs/rel-101',
      updatedAt: new Date().toISOString(),
    },
  });
}
