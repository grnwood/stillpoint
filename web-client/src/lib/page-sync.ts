export function reconcilePageContent(local: string | null, base: string | null, remote: string) {
  if (local === null || local === base || local === remote) {
    return { content: remote, conflict: false };
  }
  return { content: local, conflict: base !== remote };
}

export function hasPageEdits(content: string, serverContent: string | null) {
  return serverContent !== null && content !== serverContent;
}
