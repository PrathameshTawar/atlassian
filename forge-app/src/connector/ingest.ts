import { graph, types } from '@forge/teamwork-graph';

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
 * Builds Teamwork Graph DocumentEntity objects for external staging deployments
 * and AI evaluation reports using @forge/teamwork-graph's typed setEntities schema.
 */
export function buildSignalGraphEntities(input: ReleaseSignalSeedInput): types.DocumentEntity[] {
  const nowSeq = Date.now();
  const aclPrincipals: types.Principal[] =
    input.aiEvalReport.allowedAccountIds && input.aiEvalReport.allowedAccountIds.length > 0
      ? input.aiEvalReport.allowedAccountIds.map((accountId) => ({
          type: 'USER',
          id: accountId,
        }))
      : [{ type: 'EVERYONE' }];

  const deploymentEntity: types.DocumentEntity = {
    schemaVersion: '1.0',
    id: input.deployment.externalId,
    updateSequenceNumber: nowSeq,
    displayName: input.deployment.displayName,
    description: `${input.deployment.environment} deployment for ${input.releaseIssueKey} (${input.deployment.state})`,
    url: input.deployment.url,
    createdAt: input.deployment.updatedAt,
    lastUpdatedAt: input.deployment.updatedAt,
    permissions: {
      accessControls: [{ principals: [{ type: 'EVERYONE' }] }],
    },
    associations: {
      set: [
        {
          associationType: 'issueIdOrKeys',
          values: [input.releaseIssueKey],
        },
      ],
    },
    'atlassian:document': {
      type: {
        category: 'other',
        iconUrl: `${input.siteUrl}/favicon.ico`,
      },
      content: {
        mimeType: 'text/plain',
        text: `Deployment ${input.deployment.displayName} (${input.deployment.environment}) state=${input.deployment.state} for repository ${input.repositoryExternalId} / issue ${input.releaseIssueKey}.`,
      },
    },
  };

  const evalDocumentEntity: types.DocumentEntity = {
    schemaVersion: '1.0',
    id: input.aiEvalReport.externalId,
    updateSequenceNumber: nowSeq,
    displayName: input.aiEvalReport.title,
    url: input.aiEvalReport.url,
    createdAt: input.aiEvalReport.updatedAt,
    lastUpdatedAt: input.aiEvalReport.updatedAt,
    permissions: {
      accessControls: [{ principals: aclPrincipals }],
    },
    associations: {
      set: [
        {
          associationType: 'issueIdOrKeys',
          values: [input.releaseIssueKey],
        },
      ],
    },
    'atlassian:document': {
      type: {
        category: 'document',
        iconUrl: `${input.siteUrl}/favicon.ico`,
      },
      content: {
        mimeType: 'text/plain',
        text: `AI Eval Report for ${input.releaseIssueKey}: overall pass rate ${input.aiEvalReport.passRate}%, safety pass rate ${input.aiEvalReport.safetyPassRate}%.`,
      },
    },
  };

  return [deploymentEntity, evalDocumentEntity];
}

/**
 * Ingests external deployment + AI eval entities into Teamwork Graph
 * and fails visibly if any items are rejected.
 */
export async function ingestReleaseSignals(input: ReleaseSignalSeedInput): Promise<IngestionResult> {
  const entities = buildSignalGraphEntities(input);
  const response = await graph.setEntities({ entities });

  const results = response.results ?? [];
  const acceptedCount = results.filter((item) => item.success).length;
  const rejected = results.filter((item) => !item.success);

  if (!response.success || rejected.length > 0) {
    console.error('Teamwork Graph entity ingestion failed', {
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
    message: `Ingested ${acceptedCount} Teamwork Graph entities for ${input.releaseIssueKey}.`,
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
