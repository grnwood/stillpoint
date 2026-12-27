import { StillPointDatabase } from './db';
import { APIClient } from './api';

export class SyncManager {
  private syncInterval: number | null = null;
  private lastSyncRev: number = 0;
  private isSyncing: boolean = false;
  private running = false;
  private readonly db: StillPointDatabase;
  private readonly revisionKey: string;
  private readonly apiClient: APIClient;

  constructor(apiClient: APIClient, vaultKey: string) {
    this.apiClient = apiClient;
    this.db = new StillPointDatabase(vaultKey);
    this.revisionKey = `last_sync_rev.${vaultKey}`;
  }

  async startSync() {
    if (this.running) return;
    this.running = true;
    const stored = localStorage.getItem(this.revisionKey);
    this.lastSyncRev = stored ? parseInt(stored, 10) : 0;

    // Initial sync
    await this.pullChanges();

    if (!this.running) return;
    // Start periodic sync (every 30 seconds)
    this.syncInterval = window.setInterval(() => {
      this.pullChanges();
      this.pushChanges();
    }, 30000);
  }

  stopSync() {
    this.running = false;
    if (this.syncInterval) {
      clearInterval(this.syncInterval);
      this.syncInterval = null;
    }
  }

  async pullChanges() {
    if (!this.running || this.isSyncing) return;
    const db = this.db;
    const apiClient = this.apiClient;
    
    try {
      this.isSyncing = true;
      const result = await apiClient.syncChanges(this.lastSyncRev);
      
      // Update local cache with changes
      for (const change of result.changes) {
        if (!this.running) return;
        if (change.deleted) {
          await db.pages.delete(change.page_id);
        } else {
          // Fetch content if we don't have it cached
          const existing = await db.pages.get(change.page_id);
          if (!existing || existing.rev < change.rev) {
            try {
              const content = await apiClient.readPage(change.path);
              await db.pages.put({
                page_id: change.page_id,
                path: change.path,
                title: change.title,
                content: content.content,
                updated: change.updated,
                rev: change.rev,
                deleted: change.deleted,
                pinned: change.pinned,
              });
            } catch (error) {
              console.error(`Failed to fetch content for ${change.path}:`, error);
            }
          }
        }
      }

      // Update last sync revision
      this.lastSyncRev = result.sync_revision;
      localStorage.setItem(this.revisionKey, String(this.lastSyncRev));
      
    } catch (error) {
      console.error('Pull sync failed:', error);
    } finally {
      this.isSyncing = false;
    }
  }

  async pushChanges() {
    if (!this.running) return;
    const db = this.db;
    const apiClient = this.apiClient;
    const outboxItems = await db.outbox.toArray();
    
    for (const item of outboxItems) {
      if (!this.running) return;
      try {
        const result = await apiClient.writePage(item.path, item.content, item.rev);
        
        // Remove from outbox on success
        await db.outbox.delete(item.id!);
        
        // Update local page with new rev
        if (result.rev) {
          await db.pages.update(item.page_id, { rev: result.rev });
        }
      } catch (error: any) {
        // Handle conflict
        if (error.message.includes('409')) {
          console.warn('Conflict detected for', item.path);
          // Leave in outbox for manual resolution
          await db.outbox.update(item.id!, { retry_count: item.retry_count + 1 });
        } else {
          console.error('Push failed for', item.path, error);
          await db.outbox.update(item.id!, { retry_count: item.retry_count + 1 });
        }
        
        // Remove from outbox if retry count exceeded
        if (item.retry_count >= 5) {
          await db.outbox.delete(item.id!);
          console.error('Giving up on', item.path, 'after 5 retries');
        }
      }
    }
  }

  async queueEdit(page_id: string, path: string, content: string, rev: number) {
    await this.db.outbox.add({
      page_id,
      path,
      content,
      rev,
      created_at: Date.now(),
      retry_count: 0,
    });

    // Try to push immediately if online
    if (navigator.onLine) {
      await this.pushChanges();
    }
  }

  async getOutboxCount(): Promise<number> {
    return this.db.outbox.count();
  }
}
