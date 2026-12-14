import React, { useEffect, useState } from 'react';
import ForgeReconciler, {
  Button,
  Heading,
  Link,
  SectionMessage,
  Stack,
  Text,
  Textfield,
  useProductContext,
} from '@forge/react';
import { invoke } from '@forge/bridge';

interface DemoSeedSummary {
  createdIssues: Array<{ key: string; scenario: string; browseUrl: string; reused: boolean }>;
  graphIngested: boolean;
  graphMessage: string;
  pinnedIssueKey: string;
  pinnedIssueSummary: string;
  pinnedIssueUrl: string;
  primaryIssueKey: string;
  primaryIssueUrl: string;
  rovoAvailable: boolean;
}

interface FallbackVerdict {
  verdict: string;
  confidence: string;
  headline: string;
  executive_summary: string;
}

const App = () => {
  const context = useProductContext();
  const [loading, setLoading] = useState(false);
  const [fallbackLoading, setFallbackLoading] = useState(false);
  const [manualKey, setManualKey] = useState('');
  const [rovoAvailable, setRovoAvailable] = useState<boolean | null>(null);
  const [result, setResult] = useState<DemoSeedSummary | null>(null);
  const [fallbackVerdict, setFallbackVerdict] = useState<FallbackVerdict | null>(null);
  const [error, setError] = useState<string | null>(null);

  const projectKey =
    (context?.extension as { project?: { key?: string } } | undefined)?.project?.key ?? 'REL';
  const siteUrl = context?.siteUrl ?? '';

  useEffect(() => {
    if (!context) {
      return;
    }
    invoke<{ rovoAvailable: boolean }>('checkRovoStatus', { projectKey })
      .then((res) => setRovoAvailable(res.rovoAvailable))
      .catch(() => setRovoAvailable(false));
  }, [context, projectKey]);

  const handleSeedDemo = async () => {
    setLoading(true);
    setError(null);
    try {
      const summary = await invoke<DemoSeedSummary>('seedDemoScenario', {
        projectKey,
        siteBaseUrl: siteUrl,
      });
      setResult(summary);
      setRovoAvailable(summary.rovoAvailable);
      if (summary.primaryIssueKey) {
        setManualKey(summary.primaryIssueKey);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to seed demo release scenarios.');
    } finally {
      setLoading(false);
    }
  };

  const handleFallbackEvaluate = async () => {
    if (!manualKey.trim()) {
      setError('Enter a Jira release key first (e.g., REL-101).');
      return;
    }
    setFallbackLoading(true);
    setError(null);
    try {
      const res = await invoke<FallbackVerdict>('evaluateFallback', {
        issueKey: manualKey.trim(),
      });
      setFallbackVerdict(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Fallback evaluation failed.');
    } finally {
      setFallbackLoading(false);
    }
  };

  return (
    <Stack space="space.200">
      <Heading as="h2">Release Gate — Pre-Release Evidence Brief</Heading>
      <Text>
        Assign any release epic or ticket in project {projectKey} to @ReleaseGate to receive a cited
        GO, RISKY, NO-GO, or INSUFFICIENT EVIDENCE brief across Jira, Confluence eval pages, and Teamwork Graph.
      </Text>

      <Button appearance="primary" isDisabled={loading} onClick={handleSeedDemo}>
        {loading ? 'Loading Demo Release Scenarios...' : 'Load Demo Release Scenario'}
      </Button>

      {rovoAvailable === false && (
        <SectionMessage
          appearance="warning"
          title="Rovo Agent Assignment is off or unavailable on this Jira site"
        >
          <Text>
            @ReleaseGate was not found in the assignable agents list for project {projectKey}. You can still
            test every Release Gate workflow right here using Run Direct Release Gate Check below—it calls
            the exact same FIT-authenticated remote backend and posts the cited ADF comment onto Jira.
          </Text>
        </SectionMessage>
      )}

      <SectionMessage
        appearance="information"
        title={
          rovoAvailable === false
            ? 'Direct Release Gate Check (Rovo-off fallback active)'
            : 'Rovo not enabled or prefer a 1-click check?'
        }
      >
        <Stack space="space.100">
          <Text>
            Enter a release key below to run the exact same FIT-authenticated evaluation and post a cited
            Release Readiness Card comment directly on the Jira issue.
          </Text>
          <Textfield
            name="issueKey"
            placeholder={`${projectKey}-1`}
            value={manualKey}
            onChange={(e) => setManualKey(e.target.value)}
          />
          <Button appearance="default" isDisabled={fallbackLoading} onClick={handleFallbackEvaluate}>
            {fallbackLoading ? 'Running Release Gate...' : 'Run Direct Release Gate Check'}
          </Button>
        </Stack>
      </SectionMessage>

      {error && (
        <SectionMessage appearance="error" title="Release Gate action failed">
          <Text>{error}</Text>
        </SectionMessage>
      )}

      {result && (
        <SectionMessage appearance="success" title="Demo Release Scenarios Ready">
          <Stack space="space.100">
            <Text>
              Pinned Starter Issue:{' '}
              <Link href={result.pinnedIssueUrl || result.primaryIssueUrl}>
                {result.pinnedIssueKey || result.primaryIssueKey}
              </Link>{' '}
              — {result.pinnedIssueSummary || 'Try me: assign this to Release Gate'}
            </Text>
            <Text>
              {result.rovoAvailable
                ? `Start by assigning ${result.primaryIssueKey} to @ReleaseGate (or click Run Direct Release Gate Check above).`
                : `Rovo appears disabled here, so click Run Direct Release Gate Check above with ${result.primaryIssueKey} pre-filled.`}
            </Text>
            <Text>{result.graphMessage}</Text>
            {result.createdIssues.map((issue) => (
              <Text key={issue.key}>
                • <Link href={issue.browseUrl}>{issue.key}</Link> — {issue.scenario}
                {issue.reused ? ' (reused existing)' : ''}
              </Text>
            ))}
            <Text>
              Note: Jira-only seeding immediately triggers NO-GO (Release 2.5 blocker) and INSUFFICIENT
              EVIDENCE (Release 2.6 missing eval). Run scripts/seed_atlassian_site.py to also create linked
              Confluence eval pages for Releases 2.3 and 2.4 + INC-77.
            </Text>
          </Stack>
        </SectionMessage>
      )}

      {fallbackVerdict && (
        <SectionMessage appearance="discovery" title={fallbackVerdict.headline}>
          <Text>{fallbackVerdict.executive_summary}</Text>
        </SectionMessage>
      )}
    </Stack>
  );
};

ForgeReconciler.render(<App />);
