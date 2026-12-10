import React, { useState } from 'react';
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
  primaryIssueKey: string;
  primaryIssueUrl: string;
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
  const [result, setResult] = useState<DemoSeedSummary | null>(null);
  const [fallbackVerdict, setFallbackVerdict] = useState<FallbackVerdict | null>(null);
  const [error, setError] = useState<string | null>(null);

  const projectKey =
    (context?.extension as { project?: { key?: string } } | undefined)?.project?.key ?? 'REL';

  const handleSeedDemo = async () => {
    setLoading(true);
    setError(null);
    try {
      const summary = await invoke<DemoSeedSummary>('seedDemoScenario', {
        projectKey,
      });
      setResult(summary);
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
        Assign any release epic or ticket to @ReleaseGate to receive a cited GO, RISKY, NO-GO, or
        INSUFFICIENT EVIDENCE brief across Jira, Confluence eval pages, and Teamwork Graph.
      </Text>

      <Button appearance="primary" isDisabled={loading} onClick={handleSeedDemo}>
        {loading ? 'Loading Demo Release Scenarios...' : 'Load Demo Release Scenario'}
      </Button>

      <SectionMessage appearance="information" title="Rovo not enabled on this Jira site?">
        <Stack space="space.100">
          <Text>
            If @ReleaseGate does not appear in your Assignee picker (Rovo disabled or rolling out),
            enter a release key below to post the exact same FIT-authenticated verdict comment directly.
          </Text>
          <Textfield
            name="issueKey"
            placeholder="REL-101"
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
              Start with <Link href={result.primaryIssueUrl}>{result.primaryIssueKey}</Link> and
              assign it to @ReleaseGate.
            </Text>
            <Text>{result.graphMessage}</Text>
            {result.createdIssues.map((issue) => (
              <Text key={issue.key}>
                • <Link href={issue.browseUrl}>{issue.key}</Link> — {issue.scenario}
                {issue.reused ? ' (already present)' : ''}
              </Text>
            ))}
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
