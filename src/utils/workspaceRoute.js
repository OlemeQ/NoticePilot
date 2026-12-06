export const workspaceTabs = {
  subscription: 'subscription',
  analyze: 'analyze',
}

export const defaultWorkspaceTab = workspaceTabs.subscription
export const subscriptionWorkspaceHash = '#subscription'

export const workspaceTabHashes = {
  [workspaceTabs.subscription]: subscriptionWorkspaceHash,
  [workspaceTabs.analyze]: '#analyze',
}

export function resolveWorkspaceRoute(hash) {
  if (hash === workspaceTabHashes.analyze) {
    return {
      workspaceId: workspaceTabs.analyze,
      hash: workspaceTabHashes.analyze,
    }
  }

  return {
    workspaceId: workspaceTabs.subscription,
    hash: subscriptionWorkspaceHash,
  }
}
