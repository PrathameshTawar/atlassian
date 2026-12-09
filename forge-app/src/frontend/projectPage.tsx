import React, { useState } from 'react';
import ForgeReconciler, {
  Button,
  Heading,
  Link,
  SectionMessage,
  Stack,
  Text,
  useProductContext,
} from '@forge/react';
import { invoke } from '@forge/bridge';

interface DemoSeedSummary {
  createdIssues: Array<{ key: string; scenario: string; browseUrl: string }>;
  graphIngested: boolean;
  graphMessage: string;
  primaryIssueKey: string;
  primaryIssueUrl: string;
}

const App = () => {
  const context = useProductContext();
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<DemoSeedSummary | null>(null);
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
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to seed demo release scenarios.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <Stack space="space.200">
      <Heading as="h2">Release Gate — Pre-Release Readiness Agent</Heading>
      <Text>
        Assign a release ticket to @ReleaseGate to receive a cited, user-permissioned GO / RISKY / NO-GO
        verdict across Jira, Confluence, and Teamwork Graph signals.
      </Text>

      <Button appearance="primary" isDisabled={loading} onClick={handleSeedDemo}>
        {loading ? 'Loading Demo Release Scenario...' : 'Load Demo Release Scenario'}
      </Button>

      {error && (
        <SectionMessage appearance="error" title="Demo setup failed">
          <Text>{error}</Text>
        </SectionMessage>
      )}

      {result && (
        <SectionMessage appearance="success" title="Demo Release Scenarios Ready">
          <Stack space="space.100">
            <Text>
              Assign{' '}
              <Link href={result.primaryIssueUrl}>{result.primaryIssueKey}</Link>{' '}
              to @ReleaseGate to see your first NO-GO verdict.
            </Text>
            <Text>{result.graphMessage}</Text>
            {result.createdIssues.map((issue) => (
              <Text key={issue.key}>
                • <Link href={issue.browseUrl}>{issue.key}</Link> — {issue.scenario}
              </Text>
            ))}
          </Stack>
        </SectionMessage>
      )}
    </Stack>
  );
};

ForgeReconciler.render(<App />);
