import { authenticatedEvents } from './events'

const API = document.querySelector('meta[name="devicekit-api"]')?.content || import.meta.env.VITE_API_URL || 'http://127.0.0.1:7317'
const apiKey = () => import.meta.env.VITE_API_KEY || localStorage.getItem('devicekit_api_key') || ''

// Identity/RBAC (plan 20): the login-session token + active workspace live in localStorage.
const SESSION_LS = 'devicekit_session'
const WORKSPACE_LS = 'devicekit_workspace'

export function getSessionToken() {
  return localStorage.getItem(SESSION_LS) || ''
}
export function setSessionToken(token) {
  if (token) localStorage.setItem(SESSION_LS, token)
  else localStorage.removeItem(SESSION_LS)
}
export function getActiveWorkspace() {
  return localStorage.getItem(WORKSPACE_LS) || ''
}
export function setActiveWorkspace(id) {
  if (id) localStorage.setItem(WORKSPACE_LS, id)
  else localStorage.removeItem(WORKSPACE_LS)
}

function authHeaders() {
  const headers = {}
  const key = apiKey()
  if (key) headers['X-API-Key'] = key
  const token = getSessionToken()
  if (token) headers['X-Session-Token'] = token
  const ws = getActiveWorkspace()
  if (ws) headers['X-Workspace-Id'] = ws
  return headers
}

async function request(url, options = {}) {
  const headers = { 'Content-Type': 'application/json', ...authHeaders(), ...options.headers }
  const res = await fetch(`${API}${url}`, {
    ...options,
    headers,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ error: res.statusText }))
    const e = new Error(err.error || res.statusText)
    e.status = res.status
    e.body = err
    throw e
  }
  if (res.status === 204) return null
  return res.json()
}

export const api = {
  // Dashboard
  getStats: () => request('/dashboard/stats'),
  getDevices: () => request('/devices'),

  // Node Detail
  getDevice: (id) => request(`/devices/${id}`),
  getDiagnostics: (id) => request(`/devices/${id}/diagnostics`),
  getProperties: (id) => request(`/devices/${id}/properties`),
  runAdb: (id, cmd) =>
    request(`/devices/${id}/adb`, {
      method: 'POST',
      body: JSON.stringify({ command: cmd }),
    }),
  reboot: (id) => request(`/devices/${id}/reboot`, { method: 'POST' }),
  screenshotUrl: (id) => `${API}/devices/${id}/screenshot`,
  getFiles: (id, path) =>
    request(`/devices/${id}/files${path ? `?path=${encodeURIComponent(path)}` : ''}`),
  searchFiles: (id, query, path) => {
    const params = new URLSearchParams({ query })
    if (path) params.set('path', path)
    return request(`/devices/${id}/files/search?${params}`)
  },
  uploadFile: (id, file, remotePath) => {
    const form = new FormData()
    form.append('file', file)
    const headers = authHeaders()
    return fetch(`${API}/devices/${id}/files/upload?path=${encodeURIComponent(remotePath)}`, {
      method: 'POST',
      headers,
      body: form,
    }).then(r => {
      if (!r.ok) throw new Error('Upload failed')
      return r.json()
    })
  },
  downloadFileUrl: (id, path) =>
    `${API}/devices/${id}/files/download?path=${encodeURIComponent(path)}`,

  // File Explorer extension (devicekit-explorer) — device-scoped /ext/<slug>/... verbs.
  explorerList: (id, path) =>
    request(`/ext/devicekit-explorer/devices/${id}/files?path=${encodeURIComponent(path || '/sdcard')}`),
  explorerDelete: (id, path) =>
    request(`/ext/devicekit-explorer/devices/${id}/files`, {
      method: 'DELETE',
      body: JSON.stringify({ path }),
    }),
  explorerMkdir: (id, path) =>
    request(`/ext/devicekit-explorer/devices/${id}/files/mkdir`, {
      method: 'POST',
      body: JSON.stringify({ path }),
    }),
  explorerRename: (id, from, to) =>
    request(`/ext/devicekit-explorer/devices/${id}/files/rename`, {
      method: 'POST',
      body: JSON.stringify({ from, to }),
    }),
  explorerPreviewUrl: (id, path) =>
    `${API}/ext/devicekit-explorer/devices/${id}/files/preview?path=${encodeURIComponent(path)}`,

  // Pipeline
  getBuilds: () => request('/pipeline/builds'),
  getBuild: (id) => request(`/pipeline/builds/${id}`),
  startBuild: (data) =>
    request('/pipeline/builds', { method: 'POST', body: JSON.stringify(data || {}) }),
  getBuildFailures: (id) => request(`/pipeline/builds/${id}/failures`),
  updateBuildStatus: (id, status) =>
    request(`/pipeline/builds/${id}/status`, {
      method: 'PUT',
      body: JSON.stringify({ status }),
    }),
  getBuildScreenshot: (buildId, testIndex) =>
    `${API}/pipeline/builds/${buildId}/screenshots/${testIndex}`,

  // Device locking
  getAvailableDevices: () => request('/devices/available'),
  lockDevice: (id, owner, timeout) =>
    request(`/devices/${id}/lock`, {
      method: 'POST',
      body: JSON.stringify({ owner, ...(timeout ? { timeout } : {}) }),
    }),
  unlockDevice: (id, owner) =>
    request(`/devices/${id}/unlock`, {
      method: 'POST',
      body: JSON.stringify({ owner }),
    }),

  // Queue
  getQueueStatus: () => request('/queue/status'),

  // Alerts & Activities
  getAlerts: (params) => {
    const q = new URLSearchParams(params).toString()
    return request(`/alerts${q ? `?${q}` : ''}`)
  },
  createAlert: (data) =>
    request('/alerts', { method: 'POST', body: JSON.stringify(data) }),
  dismissAlert: (id) => request(`/alerts/${id}/dismiss`, { method: 'PUT' }),
  getActivities: (params) => {
    const q = new URLSearchParams(params).toString()
    return request(`/activities${q ? `?${q}` : ''}`)
  },

  // Config
  getConfig: () => request('/config'),
  updateConfig: (data) =>
    request('/config', { method: 'PUT', body: JSON.stringify(data) }),

  getHealth: () => request('/health'),

  // Settings (durable, schema-backed — plan 12)
  getSettings: () => request('/settings'),
  templateAccess: (data) => request('/settings/template-access',
    data ? { method: 'POST', body: JSON.stringify(data) } : {}),
  updateSettings: (data) =>
    request('/settings', { method: 'PUT', body: JSON.stringify(data) }),

  // Prompture Hub (plan 19) — server-side probe of the configured hub
  getAiHubHealth: () => request('/ai/hub/health'),

  // Automations
  getStepTypes: () => request('/automations/step-types'),
  getAutomations: ({operations = false} = {}) => request(operations ? '/automations?operations=1' : '/automations'),
  getAutomationTemplates: () => request('/automations/templates'),
  phoneLibrary: () => request('/automations/library'),
  requestWorkflowApproval: (id, data) => request('/automations/'+encodeURIComponent(id)+'/approval-requests',
    {method:'POST', body:JSON.stringify(data)}),
  workflowApprovals: (state, offset=0) => request('/automations/approval-requests?state='+state+'&offset='+offset),
  workflowApproval: id => request('/automations/approval-requests/'+encodeURIComponent(id)),
  decideWorkflowApproval: (id, data) => request('/automations/approval-requests/'+encodeURIComponent(id)+'/decision',
    {method:'POST', body:JSON.stringify(data)}),
  actionHealth: mode => request('/automations/action-health?mode=' + encodeURIComponent(mode)),
  feedConnections: () => request('/automations/feed-connections'),
  createFeed: data => request('/automations/feed-connections', {method:'POST', body:JSON.stringify(data)}),
  sourceIntake: id => request('/automations/feed-connections/'+encodeURIComponent(id)+'/intake'),
  sourceDeliveryKey: (id, generation, hours) => request('/automations/feed-connections/'+encodeURIComponent(id)+'/delivery-key',
    {method:'POST',body:JSON.stringify({generation,hours})}),
  submitSource: (source, format, body) => request('/automations/feed-connections/'+encodeURIComponent(source.id)+'/deliver?format='+encodeURIComponent(format),
    {method:'POST',headers:{'X-Source-Revision':String(source.revision),'Content-Type':format==='rss'?'application/xml':'application/json'},body}),
  setFeedEnabled: (id, enabled, revision) => request('/automations/feed-connections/'+encodeURIComponent(id),
    {method:'PUT', body:JSON.stringify({enabled,revision})}),
  feedItems: (id, cursor) => request('/automations/feed-connections/'+encodeURIComponent(id)+'/items'+
    (cursor ? '?cursor='+encodeURIComponent(cursor) : '')),
  feedDigests: id => request('/automations/feed-connections/'+encodeURIComponent(id)+'/digests'),
  feedDigest: (id, digest) => request('/automations/feed-connections/'+encodeURIComponent(id)+'/digests/'+encodeURIComponent(digest)),
  phoneOperations: (data) => request('/automations/phone-operations',
    data ? { method: 'PUT', body: JSON.stringify(data) } : {}),
  workflowLimits: (id, changes) => request('/automations/' + encodeURIComponent(id) + '/limits',
    changes ? {method:'PUT', body:JSON.stringify(changes)} : undefined),
  templatePackages: () => request('/automations/library/packages'),
  phoneTask: (op, data) => request('/automations/library/' + op, {
    method: 'POST', body: JSON.stringify(data),
  }),
  activation: (id, data) => request('/automations/' + id + '/activation',
    data ? { method: 'POST', body: JSON.stringify(data) } : {}),
  previewTemplate: (slug, inputs, signal) =>
    request(`/automations/templates/${encodeURIComponent(slug)}/preview`, {
      method: 'POST', body: JSON.stringify({ inputs }), signal,
    }),
  installTemplate: (slug, inputs, fingerprint) =>
    request(`/automations/templates/${encodeURIComponent(slug)}/install`, {
      method: 'POST', body: JSON.stringify({ inputs, fingerprint }),
    }),
  getAutomation: (id) => request(`/automations/${id}`),
  createAutomation: (data) =>
    request('/automations', { method: 'POST', body: JSON.stringify(data) }),
  updateAutomation: (id, data) =>
    request(`/automations/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteAutomation: (id) =>
    request(`/automations/${id}`, { method: 'DELETE' }),
  runAutomation: (id, deviceId, selfHeal = false, fingerprint) =>
    request(`/automations/${id}/run`, {
      method: 'POST',
      body: JSON.stringify({ device_id: deviceId, self_heal: selfHeal, fingerprint }),
    }),
  getAutomationRuns: (params) => {
    const q = new URLSearchParams(params).toString()
    return request(`/automations/runs${q ? `?${q}` : ''}`)
  },
  rehearseAutomation: (id, data) => request(`/automations/${id}/rehearsal`, {
    method: 'POST', body: JSON.stringify(data),
  }),
  getAutomationRun: (id) => request(`/automations/runs/${id}`),
  reviewSelectorRepair: (id, data) => request(`/automations/runs/${id}/selector-repair`, {
    method: 'POST', body: JSON.stringify(data),
  }),
  getRunReviews: (state, offset = 0, limit = 25) =>
    request('/automations/run-reviews?' + new URLSearchParams({ state, offset, limit })),
  getSharedPosts: (state, offset) =>
    request('/automations/shared-posts?' + new URLSearchParams({ state, offset })),
  sharePost: (url, topic) => request('/automations/shared-posts', {
    method: 'POST', body: JSON.stringify({ url, topic }),
  }),
  dismissPost: id => request('/automations/shared-posts/' + id + '/dismiss', { method: 'POST' }),
  getSharedPostDigest: () => request('/automations/shared-posts/digest'),
  resolveRunReview: (id, observed) => request(`/automations/runs/${id}/review`, {
    method: 'POST', body: JSON.stringify(observed),
  }),
  cancelAutomationRun: (id) =>
    request(`/automations/runs/${id}/cancel`, { method: 'POST' }),

  // Workflow graphs (plan 22) — tramo WorkflowDoc storage + node pack + triggers
  getNodePack: () => request('/automations/node-pack'),
  getAutomationGraph: (id) => request(`/automations/${id}/graph`),
  getAutomationOrder: (id) => request(`/automations/${id}/ordered`),
  previewAutomationOrder: (id, steps, fingerprint) => request(`/automations/${id}/ordered/preview`, {
    method: 'POST', body: JSON.stringify({ steps, fingerprint }),
  }),
  simulateAutomation: (id, data) => request(id ? `/automations/${id}/simulate` : '/automations/simulate', {
    method: 'POST', body: JSON.stringify(data),
  }),
  listWorkflowSamples: (id) => request(`/automations/${id}/samples`),
  getWorkflowSample: (id, sample) => request(`/automations/${id}/samples/${sample}`),
  saveWorkflowSample: (id, data) => request(`/automations/${id}/samples`, {
    method: 'POST', body: JSON.stringify(data),
  }),
  deleteWorkflowSample: (id, sample) => request(`/automations/${id}/samples/${sample}`, { method: 'DELETE' }),
  saveAutomationGraph: (id, graph, fingerprint) =>
    request(`/automations/${id}/graph`, { method: 'PUT', body: JSON.stringify({ graph, fingerprint }) }),
  validateAutomationGraph: (id, graph) =>
    request(`/automations/${id}/validate`, {
      method: 'POST',
      body: JSON.stringify(graph ? { graph } : {}),
    }),
  getWebhookToken: (id) => request(`/automations/${id}/webhook-token`),
  createWebhookToken: (id, rotate = false) =>
    request(`/automations/${id}/webhook-token`, {
      method: 'POST',
      body: JSON.stringify({ rotate }),
    }),
  revokeWebhookToken: (id) =>
    request(`/automations/${id}/webhook-token`, { method: 'DELETE' }),

  // Recording
  startRecording: (deviceId, semantic = false) =>
    request('/automations/record/start', {
      method: 'POST',
      body: JSON.stringify({ device_id: deviceId, semantic }),
    }),
  recordPhoneTap: (sessionId, data) => request(`/automations/record/${sessionId}/tap`, {
    method:'POST',body:JSON.stringify(data),
  }),
  stopRecording: (sessionId, saveAs) =>
    request('/automations/record/stop', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, save_as:saveAs }),
    }),
  recordAction: (sessionId, action) =>
    request('/automations/record/action', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, action }),
    }),

  // Schedules
  getSchedules: (automationId) => {
    const q = automationId ? `?automation_id=${automationId}` : ''
    return request(`/automations/schedules${q}`)
  },
  createSchedule: (data) =>
    request('/automations/schedules', { method: 'POST', body: JSON.stringify(data) }),
  updateSchedule: (id, data) =>
    request(`/automations/schedules/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteSchedule: (id) =>
    request(`/automations/schedules/${id}`, { method: 'DELETE' }),

  // Failure screenshots
  getFailureScreenshotUrl: (runId, stepIndex) =>
    `${API}/automations/runs/${runId}/screenshots/${stepIndex}`,

  // Clone / Export / Import
  cloneAutomation: (id, name) =>
    request(`/automations/${id}/clone`, {
      method: 'POST',
      body: JSON.stringify(name ? { name } : {}),
    }),
  exportAutomation: (id) => request(`/automations/${id}/export`),
  importAutomation: (data) =>
    request('/automations/import', { method: 'POST', body: JSON.stringify(data) }),

  // NL Automation (AI-powered)
  generateSteps: (description, deviceId) =>
    request('/automations/generate', {
      method: 'POST',
      body: JSON.stringify({ description, device_id: deviceId }),
    }),
  refineStep: (step, instruction, deviceId) =>
    request('/automations/refine-step', {
      method: 'POST',
      body: JSON.stringify({ step, instruction, device_id: deviceId }),
    }),
  explainAutomation: (id) => request(`/automations/${id}/explain`),
  getUiHierarchy: (deviceId) => request(`/devices/${deviceId}/ui-hierarchy`),

  // Visual Regression Testing
  getBaselines: (automationId) => request(`/automations/${automationId}/baselines`),
  createBaseline: (automationId, data) =>
    request(`/automations/${automationId}/baselines`, {
      method: 'POST', body: JSON.stringify(data),
    }),
  getBaseline: (automationId, baselineId) =>
    request(`/automations/${automationId}/baselines/${baselineId}`),
  getBaselineImageUrl: (automationId, baselineId) =>
    `${API}/automations/${automationId}/baselines/${baselineId}/image`,
  updateBaseline: (automationId, baselineId, data) =>
    request(`/automations/${automationId}/baselines/${baselineId}`, {
      method: 'PUT', body: JSON.stringify(data),
    }),
  deleteBaseline: (automationId, baselineId) =>
    request(`/automations/${automationId}/baselines/${baselineId}`, { method: 'DELETE' }),
  compareBaseline: (automationId, baselineId, data) =>
    request(`/automations/${automationId}/baselines/${baselineId}/compare`, {
      method: 'POST', body: JSON.stringify(data),
    }),
  getRegressionReport: (runId) => request(`/automations/runs/${runId}/regression-report`),

  // Debug Bundles
  generateDebugBundle: (deviceId, trigger = 'manual', context = {}) =>
    request(`/devices/${deviceId}/debug-bundle`, {
      method: 'POST',
      body: JSON.stringify({ trigger, context }),
    }),
  listDebugBundles: (params = {}) => {
    const q = new URLSearchParams(params).toString()
    return request(`/debug-bundles${q ? `?${q}` : ''}`)
  },
  getDebugBundle: (id) => request(`/debug-bundles/${id}`),
  downloadDebugBundleUrl: (id) => `${API}/debug-bundles/${id}/download`,
  analyzeDebugBundle: (id) =>
    request(`/debug-bundles/${id}/analyze`, { method: 'POST' }),
  shareDebugBundle: (id, expiresHours = 24) =>
    request(`/debug-bundles/${id}/share`, {
      method: 'POST',
      body: JSON.stringify({ expires_hours: expiresHours }),
    }),
  sharedBundleUrl: (token) => `${API}/debug-bundles/share/${token}`,
  deleteDebugBundle: (id) =>
    request(`/debug-bundles/${id}`, { method: 'DELETE' }),

  // Device interaction
  tap: (id, x, y) =>
    request(`/devices/${id}/tap`, {
      method: 'POST',
      body: JSON.stringify({ x, y }),
    }),
  press: (id, action) =>
    request(`/devices/${id}/press`, {
      method: 'POST',
      body: JSON.stringify({ action }),
    }),
  swipe: (id, direction) =>
    request(`/devices/${id}/swipe`, {
      method: 'POST',
      body: JSON.stringify({ direction }),
    }),
  swipeCoords: (id, startX, startY, endX, endY, duration = 400) =>
    request(`/devices/${id}/swipe`, {
      method: 'POST',
      body: JSON.stringify({ startX, startY, endX, endY, duration }),
    }),

  // Fleet Management
  getFleetGroups: () => request('/fleet/groups'),
  getFleetGroup: (id) => request(`/fleet/groups/${id}`),
  createFleetGroup: (data) =>
    request('/fleet/groups', { method: 'POST', body: JSON.stringify(data) }),
  updateFleetGroup: (id, data) =>
    request(`/fleet/groups/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteFleetGroup: (id) =>
    request(`/fleet/groups/${id}`, { method: 'DELETE' }),
  addDeviceToGroup: (groupId, deviceId) =>
    request(`/fleet/groups/${groupId}/devices`, {
      method: 'POST',
      body: JSON.stringify({ device_id: deviceId }),
    }),
  removeDeviceFromGroup: (groupId, deviceId) =>
    request(`/fleet/groups/${groupId}/devices/${deviceId}`, { method: 'DELETE' }),
  bulkCommand: (groupId, command) =>
    request(`/fleet/groups/${groupId}/bulk/command`, {
      method: 'POST',
      body: JSON.stringify({ command }),
    }),
  bulkInstall: (groupId) =>
    request(`/fleet/groups/${groupId}/bulk/install`, { method: 'POST' }),
  bulkReboot: (groupId) =>
    request(`/fleet/groups/${groupId}/bulk/reboot`, { method: 'POST' }),
  getDeviceTags: (id) => request(`/devices/${id}/tags`),
  updateDeviceTags: (id, tags) =>
    request(`/devices/${id}/tags`, { method: 'PUT', body: JSON.stringify({ tags }) }),
  getFleetHealth: () => request('/fleet/health'),
  getFleetComparison: (deviceIds) =>
    request(`/fleet/compare?devices=${deviceIds.join(',')}`),
  onboardDevice: (id) => request(`/devices/${id}/onboard`, { method: 'POST' }),

  // Entity omnisearch (plan 26) — one authz-scoped call across all entities for the palette.
  search: (q) => request(`/search?q=${encodeURIComponent(q)}`),

  // Fleet Query Language
  fleetQuery: (expression, format = 'json') =>
    request(`/fleet/query?q=${encodeURIComponent(expression)}&format=${format}`),
  fleetQueryValidate: (expression) =>
    request('/fleet/query/validate', { method: 'POST', body: JSON.stringify({ expression }) }),
  getQueryFields: () => request('/fleet/query/fields'),
  getQueryPresets: () => request('/fleet/query/presets'),
  getSavedQueries: () => request('/fleet/queries'),
  getSavedQuery: (id) => request(`/fleet/queries/${id}`),
  createSavedQuery: (data) =>
    request('/fleet/queries', { method: 'POST', body: JSON.stringify(data) }),
  updateSavedQuery: (id, data) =>
    request(`/fleet/queries/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteSavedQuery: (id) =>
    request(`/fleet/queries/${id}`, { method: 'DELETE' }),
  fleetQueryBulkAction: (expression, action, params = {}) =>
    request('/fleet/query/bulk-action', {
      method: 'POST',
      body: JSON.stringify({ expression, action, params }),
    }),

  // Profiles
  getProfiles: () => request('/profiles'),
  getProfile: (id) => request(`/profiles/${id}`),
  getProfileByDevice: (deviceId) => request(`/profiles/device/${deviceId}`),
  createProfile: (data) =>
    request('/profiles', { method: 'POST', body: JSON.stringify(data) }),
  updateProfile: (id, data) =>
    request(`/profiles/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteProfile: (id) =>
    request(`/profiles/${id}`, { method: 'DELETE' }),

  // AI Agent
  getAgentStatusAll: () => request('/agent/status'),
  getAgentStatus: (deviceId) => request(`/agent/${deviceId}/status`),
  startAgent: (deviceId) =>
    request(`/agent/${deviceId}/start`, { method: 'POST' }),
  stopAgent: (deviceId) =>
    request(`/agent/${deviceId}/stop`, { method: 'POST' }),
  sendCommand: (deviceId, command, priority = 'normal') =>
    request(`/agent/${deviceId}/command`, {
      method: 'POST',
      body: JSON.stringify({ command, priority }),
    }),
  getAgentCommands: (deviceId) => request(`/agent/${deviceId}/commands`),
  getAgentLogs: (deviceId) => request(`/agent/${deviceId}/logs`),

  // Streaming
  streamUrl: (id, fps, quality) => {
    const params = new URLSearchParams({ fps: String(fps), quality: String(quality) })
    const key = apiKey()
    if (key) params.set('api_key', key)
    return `${API}/devices/${id}/stream?${params}`
  },
  getStreamStatus: (id) => request(`/devices/${id}/stream/status`),

  // Session recording (stream)
  startStreamRecording: (id, data) =>
    request(`/devices/${id}/sessions/record`, { method: 'POST', body: JSON.stringify(data || {}) }),
  stopStreamRecording: (id, sessionId) =>
    request(`/devices/${id}/sessions/${sessionId}/stop`, { method: 'POST' }),
  getStreamSessions: (id) => request(`/devices/${id}/sessions`),
  getStreamSession: (id, sessionId) => request(`/devices/${id}/sessions/${sessionId}`),
  getStreamFrameUrl: (id, sessionId, frameIndex) =>
    `${API}/devices/${id}/sessions/${sessionId}/frames/${frameIndex}`,
  recordStreamEvent: (id, sessionId, event) =>
    request(`/devices/${id}/sessions/${sessionId}/events`, {
      method: 'POST', body: JSON.stringify(event),
    }),

  // Extensions (platform + marketplace)
  getContributions: () => request('/extensions/contributions'),
  getSdkVersion: () => request('/extensions/sdk-version'),
  getManifestSpec: () => request('/extensions/manifest-spec'),
  getExtensions: () => request('/extensions'),
  getExtension: (slug) => request(`/extensions/${slug}`),
  getExtensionRegistry: (refresh = false) =>
    request(`/extensions/registry${refresh ? '?refresh=1' : ''}`),
  getExtensionUpdates: (refresh = false) =>
    request(`/extensions/updates${refresh ? '?refresh=1' : ''}`),
  previewExtension: (body) =>
    request('/extensions/preview', { method: 'POST', body: JSON.stringify(body) }),
  installExtension: (body) =>
    request('/extensions/install', { method: 'POST', body: JSON.stringify(body) }),
  installExtensionUpload: (file, force = false) => {
    const form = new FormData()
    form.append('file', file)
    if (force) form.append('force', '1')
    const headers = authHeaders()
    return fetch(`${API}/extensions/install-upload`, { method: 'POST', headers, body: form })
      .then((r) => {
        if (!r.ok) return r.json().then((e) => { throw new Error(e.error || 'Upload failed') })
        return r.json()
      })
  },
  uninstallExtension: (slug, purge = false) =>
    request(`/extensions/${slug}${purge ? '?purge=1' : ''}`, { method: 'DELETE' }),
  updateExtension: (slug) =>
    request(`/extensions/${slug}/update`, { method: 'POST' }),
  enableExtension: (slug) =>
    request(`/extensions/${slug}/enable`, { method: 'POST' }),
  disableExtension: (slug) =>
    request(`/extensions/${slug}/disable`, { method: 'POST' }),
  getExtensionConfig: (slug) => request(`/extensions/${slug}/config`),
  selectDriverBuild: (ext, action, build) => request(`/extensions/${ext.slug}/builds/${action}`, {
    method: 'POST', body: JSON.stringify({installed: ext.sha256, build}),
  }),
  updateExtensionConfig: (slug, data) =>
    request(`/extensions/${slug}/config`, { method: 'PUT', body: JSON.stringify(data) }),

  // Jobs & Scheduler (plan 05)
  listJobs: (params = {}) => {
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')
    ).toString()
    return request(`/jobs${qs ? `?${qs}` : ''}`)
  },
  getJob: (id) => request(`/jobs/${id}`),
  getJobStats: () => request('/jobs/stats'),
  retryJob: (id) => request(`/jobs/${id}/retry`, { method: 'POST' }),
  cancelJob: (id) => request(`/jobs/${id}/cancel`, { method: 'POST' }),
  listScheduledJobs: () => request('/jobs/schedules'),
  runScheduledJob: (id) => request(`/jobs/schedules/${id}/run`, { method: 'POST' }),
  setScheduledJobEnabled: (id, enabled) =>
    request(`/jobs/schedules/${id}`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),

  // AI Agent (Prompture)
  getConversationHistory: (deviceId) => request(`/devices/${deviceId}/conversation/history`),
  clearConversation: (deviceId) => request(`/devices/${deviceId}/conversation`, { method: 'DELETE' }),
  getAgentUsage: (deviceId) => request(`/devices/${deviceId}/agent/usage`),
  switchAgentModel: (deviceId, modelName) =>
    request(`/devices/${deviceId}/agent/model`, {
      method: 'PATCH',
      body: JSON.stringify({ model_name: modelName }),
    }),

  // AI Confirmation Gate (plan 13)
  getAgentPending: (deviceId) => request(`/devices/${deviceId}/agent/pending`),
  confirmAgentAction: (deviceId, actionId, approve) =>
    request(`/devices/${deviceId}/agent/confirm`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, approve }),
    }),
  getAgentMode: (deviceId) => request(`/devices/${deviceId}/agent/mode`),
  setAgentMode: (deviceId, mode) =>
    request(`/devices/${deviceId}/agent/mode`, {
      method: 'PUT',
      body: JSON.stringify({ mode }),
    }),
  getAgentAudit: (deviceId, limit = 100) =>
    request(`/devices/${deviceId}/agent/audit?limit=${limit}`),

  // Notifications (plan 06)
  getNotifications: (params = {}) => {
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')
    ).toString()
    return request(`/notifications${qs ? `?${qs}` : ''}`)
  },
  getNotification: (id) => request(`/notifications/${id}`),
  getUnreadCount: () => request('/notifications/unread-count'),
  getNotificationEvents: () => request('/notifications/events'),
  markNotificationRead: (id, read = true) =>
    request(`/notifications/${id}/read`, { method: 'PUT', body: JSON.stringify({ read }) }),
  markAllNotificationsRead: () =>
    request('/notifications/read-all', { method: 'PUT' }),
  deleteNotification: (id) => request(`/notifications/${id}`, { method: 'DELETE' }),
  clearNotifications: () => request('/notifications', { method: 'DELETE' }),
  getNotificationChannels: () => request('/notifications/channels'),
  getNotificationChannel: (channel) => request(`/notifications/channels/${channel}`),
  updateNotificationChannel: (channel, data) =>
    request(`/notifications/channels/${channel}`, { method: 'PUT', body: JSON.stringify(data) }),
  testNotificationChannel: (channel) =>
    request(`/notifications/channels/${channel}/test`, { method: 'POST' }),
  getNotificationPreferences: () => request('/notifications/preferences'),
  updateNotificationPreferences: (data) =>
    request('/notifications/preferences', { method: 'PUT', body: JSON.stringify(data) }),
  setNotificationMute: (data) =>
    request('/notifications/preferences/mute', { method: 'PUT', body: JSON.stringify(data) }),

  // Agent Security & Fleet Registry (plan 07)
  getPendingAgents: () => request('/agent-devices/pending'),
  claimAgent: (code, passphrase) =>
    request('/agent-devices/claim', {
      method: 'POST',
      body: JSON.stringify({ code, passphrase }),
    }),
  getDeviceCommands: (params = {}) => {
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')
    ).toString()
    return request(`/device-commands${qs ? `?${qs}` : ''}`)
  },

  // Agent Lifecycle (plan 25)
  getAgentPrimitives: () => request('/agent-device/primitives'),
  surveyDevice: (id, body) =>
    request(`/agent-device/${id}/survey`, { method: 'POST', body: JSON.stringify(body) }),
  getAgentVersions: () => request('/agent-device/versions'),

  // OTA agent updates (plan 25 part 3)
  getOtaPubkey: () => request('/agent-device/ota/pubkey'),
  getOtaReleases: () => request('/agent-device/ota/releases'),
  createOtaRelease: (body) =>
    request('/agent-device/ota/releases', { method: 'POST', body: JSON.stringify(body) }),
  yankOtaRelease: (id) =>
    request(`/agent-device/ota/releases/${id}/yank`, { method: 'POST' }),
  getOtaRollouts: (status) =>
    request(`/agent-device/ota/rollouts${status ? `?status=${status}` : ''}`),
  getOtaRollout: (id) => request(`/agent-device/ota/rollouts/${id}`),
  createOtaRollout: (body) =>
    request('/agent-device/ota/rollouts', { method: 'POST', body: JSON.stringify(body) }),
  rollbackOtaRollout: (id, reason) =>
    request(`/agent-device/ota/rollouts/${id}/rollback`, {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),
  pauseOtaRollout: (id, paused) =>
    request(`/agent-device/ota/rollouts/${id}/pause`, {
      method: 'POST',
      body: JSON.stringify({ paused }),
    }),

  // Onboarding state machine (plan 25 part 4)
  getOnboardingSessions: (state) =>
    request(`/onboarding${state ? `?state=${state}` : ''}`),
  getOnboardingSession: (id) => request(`/onboarding/${id}`),
  restartOnboarding: (id) => request(`/onboarding/${id}/restart`, { method: 'POST' }),
  onboardDevice: (deviceId) =>
    request(`/agent-device/${deviceId}/onboard`, { method: 'POST', body: '{}' }),

  // Backup / DR (plan 25 part 6)
  getBackups: () => request('/backups'),
  createBackup: () => request('/backups', { method: 'POST', body: '{}' }),
  deleteBackup: (id) => request(`/backups/${id}`, { method: 'DELETE' }),
  verifyBackup: (id) => request(`/backups/${id}/verify`, { method: 'POST' }),
  runBackupDrill: (backupId) =>
    request('/backups/drill', { method: 'POST', body: JSON.stringify({ backup_id: backupId }) }),
  getRestoreConfidence: () => request('/backups/restore-confidence'),

  // Agent-plugin manifest contract (plan 25 part 5)
  getAgentPlugins: () => request('/agent-plugins'),
  getAgentPluginOrder: () => request('/agent-plugins/order'),
  validateAgentPlugin: (manifest) =>
    request('/agent-plugins/validate', { method: 'POST', body: JSON.stringify({ manifest }) }),
  declareAgentPlugin: (manifest) =>
    request('/agent-plugins', { method: 'POST', body: JSON.stringify({ manifest }) }),
  deleteAgentPlugin: (id) => request(`/agent-plugins/${id}`, { method: 'DELETE' }),

  // Metrics History (plan 08)
  getMetricsCatalog: () => request('/metrics/catalog'),
  getDeviceMetrics: (id, metric = 'battery_pct', period = '24h') =>
    request(`/devices/${id}/metrics?metric=${encodeURIComponent(metric)}&period=${period}`),
  getDeviceSparkline: (id, metric = 'battery_pct', period = '24h') =>
    request(`/devices/${id}/metrics/sparkline?metric=${encodeURIComponent(metric)}&period=${period}`),
  getFleetMetrics: (metric = 'battery_pct', deviceIds = null, period = '24h') => {
    const params = new URLSearchParams({ metric, period })
    if (deviceIds && deviceIds.length) params.set('devices', deviceIds.join(','))
    return request(`/fleet/metrics?${params}`)
  },
  getFleetSparklines: (metric = 'battery_pct', deviceIds = null, period = '24h') => {
    const params = new URLSearchParams({ metric, period })
    if (deviceIds && deviceIds.length) params.set('devices', deviceIds.join(','))
    return request(`/fleet/metrics/sparklines?${params}`)
  },
  getMetricAlertRules: (deviceId) =>
    request(`/metrics/alert-rules${deviceId ? `?device_id=${encodeURIComponent(deviceId)}` : ''}`),
  getMetricAlertRuleOps: () => request('/metrics/alert-rules/ops'),
  createMetricAlertRule: (data) =>
    request('/metrics/alert-rules', { method: 'POST', body: JSON.stringify(data) }),
  updateMetricAlertRule: (id, data) =>
    request(`/metrics/alert-rules/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteMetricAlertRule: (id) =>
    request(`/metrics/alert-rules/${id}`, { method: 'DELETE' }),

  // ===== Identity, RBAC, API keys, workspaces, vault, audit (plan 20) =====
  // Auth / session
  getAuthSession: () => request('/auth/session'),
  login: (username, password, code) =>
    request('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password, ...(code ? { code } : {}) }),
    }),
  logout: () => request('/auth/logout', { method: 'POST' }),
  getPermissionSchema: () => request('/auth/permissions/schema'),

  // Users (admin)
  getUsers: () => request('/users'),
  getUser: (id) => request(`/users/${id}`),
  createUser: (data) => request('/users', { method: 'POST', body: JSON.stringify(data) }),
  updateUser: (id, data) => request(`/users/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteUser: (id) => request(`/users/${id}`, { method: 'DELETE' }),

  // TOTP 2FA (self-service)
  setup2fa: () => request('/auth/2fa/setup', { method: 'POST' }),
  confirm2fa: (code) =>
    request('/auth/2fa/confirm', { method: 'POST', body: JSON.stringify({ code }) }),
  disable2fa: () => request('/auth/2fa/disable', { method: 'POST' }),

  // Invitations
  getInvitations: () => request('/invitations'),
  createInvitation: (data) =>
    request('/invitations', { method: 'POST', body: JSON.stringify(data) }),
  revokeInvitation: (id) => request(`/invitations/${id}`, { method: 'DELETE' }),
  previewInvitation: (token) => request(`/invitations/${encodeURIComponent(token)}/preview`),
  acceptInvitation: (token, username, password) =>
    request(`/invitations/${encodeURIComponent(token)}/accept`, {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }),

  // API keys (admin)
  getApiKeys: () => request('/api-keys'),
  getApiKeyScopes: () => request('/api-keys/scopes'),
  createApiKey: (data) => request('/api-keys', { method: 'POST', body: JSON.stringify(data) }),
  revokeApiKey: (id) => request(`/api-keys/${id}`, { method: 'DELETE' }),
  rotateApiKey: (id) => request(`/api-keys/${id}/rotate`, { method: 'POST' }),

  // Workspaces + members + grants
  getWorkspaces: () => request('/workspaces'),
  getWorkspace: (id) => request(`/workspaces/${id}`),
  createWorkspace: (data) => request('/workspaces', { method: 'POST', body: JSON.stringify(data) }),
  updateWorkspace: (id, data) =>
    request(`/workspaces/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteWorkspace: (id) => request(`/workspaces/${id}`, { method: 'DELETE' }),
  getWorkspaceMembers: (id) => request(`/workspaces/${id}/members`),
  addWorkspaceMember: (id, data) =>
    request(`/workspaces/${id}/members`, { method: 'POST', body: JSON.stringify(data) }),
  updateWorkspaceMember: (id, userId, role) =>
    request(`/workspaces/${id}/members/${userId}`, {
      method: 'PUT',
      body: JSON.stringify({ role }),
    }),
  removeWorkspaceMember: (id, userId) =>
    request(`/workspaces/${id}/members/${userId}`, { method: 'DELETE' }),
  getGrants: (params = {}) => {
    const q = new URLSearchParams(params).toString()
    return request(`/grants${q ? `?${q}` : ''}`)
  },
  createGrant: (data) => request('/grants', { method: 'POST', body: JSON.stringify(data) }),
  revokeGrant: (id) => request(`/grants/${id}`, { method: 'DELETE' }),

  // Secrets vault
  getVaults: () => request('/vault/vaults'),
  getVault: (id) => request(`/vault/vaults/${id}`),
  createVault: (data) => request('/vault/vaults', { method: 'POST', body: JSON.stringify(data) }),
  deleteVault: (id) => request(`/vault/vaults/${id}`, { method: 'DELETE' }),
  getVaultSecrets: (id) => request(`/vault/vaults/${id}/secrets`),
  setVaultSecret: (id, data) =>
    request(`/vault/vaults/${id}/secrets`, { method: 'POST', body: JSON.stringify(data) }),
  revealVaultSecret: (id, key) =>
    request(`/vault/vaults/${id}/secrets/${encodeURIComponent(key)}/reveal`, { method: 'POST' }),
  deleteVaultSecret: (id, key) =>
    request(`/vault/vaults/${id}/secrets/${encodeURIComponent(key)}`, { method: 'DELETE' }),

  // Audit trail (admin)
  getAuditLog: (params = {}) => {
    const q = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')
    ).toString()
    return request(`/audit${q ? `?${q}` : ''}`)
  },
}

export function subscribeToEvents(handlers = {}) {
  const params = new URLSearchParams()
  const token = getSessionToken()
  const workspace = getActiveWorkspace()
  if (workspace) params.set('workspace_id', workspace)
  const qs = params.toString()
  const url = qs ? `${API}/events/stream?${qs}` : `${API}/events/stream`
  const es = apiKey() || token ? authenticatedEvents(`${API}/events/stream`, authHeaders) : new EventSource(url)

  es.addEventListener('device_state', (e) => {
    handlers.onDeviceState?.(JSON.parse(e.data))
  })
  es.addEventListener('device_connected', (e) => {
    handlers.onDeviceConnected?.(JSON.parse(e.data))
  })
  es.addEventListener('device_disconnected', (e) => {
    handlers.onDeviceDisconnected?.(JSON.parse(e.data))
  })
  es.addEventListener('device_heartbeat', (e) => {
    handlers.onDeviceHeartbeat?.(JSON.parse(e.data))
  })
  es.addEventListener('device_event', (e) => {
    handlers.onDeviceEvent?.(JSON.parse(e.data))
  })
  es.addEventListener('alert', (e) => {
    handlers.onAlert?.(JSON.parse(e.data))
  })
  es.addEventListener('device_new', (e) => {
    handlers.onDeviceNew?.(JSON.parse(e.data))
  })
  es.addEventListener('bulk_action_complete', (e) => {
    handlers.onBulkActionComplete?.(JSON.parse(e.data))
  })
  es.addEventListener('pipeline_test', (e) => {
    handlers.onPipelineTest?.(JSON.parse(e.data))
  })
  es.addEventListener('pipeline_build', (e) => {
    handlers.onPipelineBuild?.(JSON.parse(e.data))
  })
  es.addEventListener('stream_viewer', (e) => {
    handlers.onStreamViewer?.(JSON.parse(e.data))
  })
  es.addEventListener('ota', (e) => {
    handlers.onOta?.(JSON.parse(e.data))
  })
  es.addEventListener('onboarding', (e) => {
    handlers.onOnboarding?.(JSON.parse(e.data))
  })
  es.addEventListener('backup', (e) => {
    handlers.onBackup?.(JSON.parse(e.data))
  })
  es.addEventListener('job', (e) => {
    handlers.onJob?.(JSON.parse(e.data))
  })
  es.addEventListener('notification', (e) => {
    handlers.onNotification?.(JSON.parse(e.data))
  })
  es.addEventListener('pending_action', (e) => {
    handlers.onPendingAction?.(JSON.parse(e.data))
  })
  es.addEventListener('pending_action_resolved', (e) => {
    handlers.onPendingActionResolved?.(JSON.parse(e.data))
  })
  es.addEventListener('automation_run', (e) => {
    // Graph run events in tramo RunEvent shapes (plan 22) — {run_id, type, nodeId, …}.
    handlers.onAutomationRun?.(JSON.parse(e.data))
  })
  es.onerror = () => {
    handlers.onError?.()
  }

  return es
}
