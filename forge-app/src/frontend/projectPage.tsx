import React, { useEffect, useState } from 'react';
import ForgeReconciler, {
  Box,
  Button,
  DynamicTable,
  Heading,
  Inline,
  Link,
  Lozenge,
  SectionMessage,
  Spinner,
  Stack,
  Strong,
  Text,
  Textfield,
  useProductContext,
  xcss,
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

const cardStyle = xcss({
  backgroundColor: 'elevation.surface.raised',
  borderColor: 'color.border',
  borderStyle: 'solid',
  borderWidth: 'border.width',
  borderRadius: 'radius.medium',
  padding: 'space.250',
});

const heroStyle = xcss({
  backgroundColor: 'color.background.information',
  borderColor: 'color.border.information',
  borderStyle: 'solid',
  borderWidth: 'border.width',
  borderRadius: 'radius.medium',
  padding: 'space.250',
});

const footerStyle = xcss({
  backgroundColor: 'color.background.neutral',
  borderRadius: 'radius.medium',
  padding: 'space.150',
});

function verdictAppearance(verdict: string): 'success' | 'moved' | 'removed' | 'default' {
  const normalized = verdict.toUpperCase();
  if (normalized === 'GO') return 'success';
  if (normalized === 'RISKY') return 'moved';
  if (normalized === 'NO-GO') return 'removed';
  return 'default';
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

  const seededRows =
    result?.createdIssues.map((issue, idx) => ({
      key: `row-${idx}-${issue.key}`,
      cells: [
        {
          key: 'issue',
          content: <Link href={issue.browseUrl}>{issue.key}</Link>,
        },
        {
          key: 'scenario',
          content: <Text>{issue.scenario}</Text>,
        },
        {
          key: 'state',
          content: (
            <Lozenge appearance={issue.reused ? 'default' : 'new'}>
              {issue.reused ? 'Reused' : 'Created'}
            </Lozenge>
          ),
        },
      ],
    })) ?? [];

  return (
    <Stack space="space.250">
      <Box xcss={heroStyle}>
        <Stack space="space.150">
          <Inline space="space.150" alignBlock="center" spread="space-between">
            <Heading as="h2">Release Gate — Pre-Release Evidence Brief</Heading>
            {rovoAvailable === null ? (
              <Lozenge appearance="inprogress">Checking Rovo...</Lozenge>
            ) : rovoAvailable ? (
              <Lozenge appearance="success">@ReleaseGate Active</Lozenge>
            ) : (
              <Lozenge appearance="moved">Direct Check Fallback</Lozenge>
            )}
          </Inline>
          <Text>
            Assign any release epic or ticket in project <Strong>{projectKey}</Strong> to{' '}
            <Strong>@ReleaseGate</Strong> to receive a cited verdict across Jira blockers,
            Confluence evaluation tables, and Teamwork Graph in under 60 seconds.
          </Text>
          <Inline space="space.100" alignBlock="center">
            <Lozenge appearance="success">GO</Lozenge>
            <Lozenge appearance="moved">RISKY</Lozenge>
            <Lozenge appearance="removed">NO-GO</Lozenge>
            <Lozenge appearance="default">INSUFFICIENT EVIDENCE</Lozenge>
          </Inline>
        </Stack>
      </Box>

      <Box xcss={cardStyle}>
        <Stack space="space.150">
          <Inline space="space.100" alignBlock="center" spread="space-between">
            <Heading as="h3">1. Seed 4 Demo Release Scenarios</Heading>
            <Lozenge appearance="inprogress">Idempotent</Lozenge>
          </Inline>
          <Text>
            Creates or reuses 4 release epics in <Strong>{projectKey}</Strong>: Release 2.5 (Blocked
            NO-GO), Release 2.6 (Missing Eval), Release 2.4 (RISKY), and Release 2.3 (Clean GO).
          </Text>
          <Inline space="space.150" alignBlock="center">
            <Button appearance="primary" isDisabled={loading} onClick={handleSeedDemo}>
              {loading ? 'Loading Demo Release Scenarios...' : 'Load Demo Release Scenario'}
            </Button>
            {loading && <Spinner size="small" />}
          </Inline>
        </Stack>
      </Box>

      {rovoAvailable === false && (
        <SectionMessage
          appearance="warning"
          title="Rovo Agent Assignment is off or unavailable on this Jira site"
        >
          <Text>
            @ReleaseGate was not found in the assignable agents list for project {projectKey}. Use
            Step 2 below to run the exact same FIT-authenticated remote backend and post the cited
            ADF comment onto Jira.
          </Text>
        </SectionMessage>
      )}

      <Box xcss={cardStyle}>
        <Stack space="space.150">
          <Inline space="space.100" alignBlock="center" spread="space-between">
            <Heading as="h3">2. Run Direct Release Gate Check</Heading>
            <Lozenge appearance={rovoAvailable === false ? 'moved' : 'default'}>
              {rovoAvailable === false ? 'Fallback Active' : '1-Click Check'}
            </Lozenge>
          </Inline>
          <Text>
            Enter a release key below to trigger the exact same FIT-authenticated evaluation and post
            the Release Readiness Card comment directly on the Jira issue.
          </Text>
          <Inline space="space.150" alignBlock="center">
            <Textfield
              name="issueKey"
              placeholder={`${projectKey}-1`}
              value={manualKey}
              onChange={(e) => setManualKey(e.target.value)}
            />
            <Button appearance="default" isDisabled={fallbackLoading} onClick={handleFallbackEvaluate}>
              {fallbackLoading ? 'Running Release Gate...' : 'Run Direct Release Gate Check'}
            </Button>
            {fallbackLoading && <Spinner size="small" />}
          </Inline>
        </Stack>
      </Box>

      {error && (
        <SectionMessage appearance="error" title="Release Gate action failed">
          <Text>{error}</Text>
        </SectionMessage>
      )}

      {fallbackVerdict && (
        <Box xcss={cardStyle}>
          <Stack space="space.150">
            <Inline space="space.100" alignBlock="center">
              <Lozenge appearance={verdictAppearance(fallbackVerdict.verdict)} isBold>
                {fallbackVerdict.verdict}
              </Lozenge>
              <Lozenge appearance="default">Confidence: {fallbackVerdict.confidence}</Lozenge>
              <Heading as="h3">{fallbackVerdict.headline}</Heading>
            </Inline>
            <Text>{fallbackVerdict.executive_summary}</Text>
          </Stack>
        </Box>
      )}

      {result && (
        <Box xcss={cardStyle}>
          <Stack space="space.150">
            <Inline space="space.100" alignBlock="center" spread="space-between">
              <Heading as="h3">Demo Release Scenarios Ready</Heading>
              <Lozenge appearance={result.graphIngested ? 'success' : 'default'}>
                {result.graphIngested ? 'Teamwork Graph Linked' : 'Graph Optional'}
              </Lozenge>
            </Inline>
            <SectionMessage appearance="success" title="Start Here — Pinned Starter Issue">
              <Stack space="space.100">
                <Text>
                  <Link href={result.pinnedIssueUrl || result.primaryIssueUrl}>
                    {result.pinnedIssueKey || result.primaryIssueKey}
                  </Link>{' '}
                  — {result.pinnedIssueSummary || 'Try me: assign this to Release Gate'}
                </Text>
                <Text>
                  {result.rovoAvailable
                    ? `Assign ${result.primaryIssueKey} to @ReleaseGate (or click Run Direct Release Gate Check above).`
                    : `Rovo appears disabled here—click Run Direct Release Gate Check above with ${result.primaryIssueKey} pre-filled.`}
                </Text>
              </Stack>
            </SectionMessage>

            <DynamicTable
              head={{
                cells: [
                  { key: 'issue', content: 'Issue Key' },
                  { key: 'scenario', content: 'Scenario' },
                  { key: 'state', content: 'Status' },
                ],
              }}
              rows={seededRows}
            />

            <Text>{result.graphMessage}</Text>
            <Text>
              Note: Jira-only seeding immediately triggers NO-GO (Release 2.5 blocker) and
              INSUFFICIENT EVIDENCE (Release 2.6 missing eval). Run scripts/seed_atlassian_site.py
              to also create linked Confluence eval pages for Releases 2.3 and 2.4 + INC-77.
            </Text>
          </Stack>
        </Box>
      )}

      <Box xcss={footerStyle}>
        <Text>
          <Strong>Trust &amp; Safety:</Strong> User-scoped reads via x-forge-oauth-user (zero admin
          bypass) · Deterministic rules decide the verdict · Comment-only by default
        </Text>
      </Box>
    </Stack>
  );
};

ForgeReconciler.render(<App />);
