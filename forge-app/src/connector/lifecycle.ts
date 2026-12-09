import { kvs } from '@forge/kvs';

export interface ConnectionChangeEvent {
  body: {
    action: 'CREATED' | 'UPDATED' | 'DELETED';
    connectionId: string;
    configProperties?: Record<string, unknown>;
  };
}

/**
 * Handles graph:connector lifecycle events when an admin creates, updates,
 * or deletes the Release Gate Teamwork Graph connection.
 */
export async function onConnectionChange(event: ConnectionChangeEvent): Promise<{ statusCode: number }> {
  const { action, connectionId, configProperties } = event.body;

  switch (action) {
    case 'CREATED':
    case 'UPDATED':
      await kvs.set(`rg_connection_${connectionId}`, {
        configuredAt: new Date().toISOString(),
        configProperties: configProperties ?? {},
      });
      await kvs.set('rg_active_connection_id', connectionId);
      return { statusCode: 200 };

    case 'DELETED':
      await kvs.delete(`rg_connection_${connectionId}`);
      const activeId = await kvs.get<string>('rg_active_connection_id');
      if (activeId === connectionId) {
        await kvs.delete('rg_active_connection_id');
      }
      return { statusCode: 200 };

    default:
      throw new Error(`Unsupported graph:connector lifecycle action: ${String(action)}`);
  }
}
