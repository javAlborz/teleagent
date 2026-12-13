'use strict';

const { WORKER_INSPECTION_ACTIONS } = require('../../lib/worker-inspection-contract');
const INSPECTION_ACTIONS = Object.freeze({
  get_homelab_status: 'homelab_status',
  get_agent_activity: 'inspect_agent_activity',
  get_latest_agent_session_message: 'inspect_agent_session_history',
  continue_agent_session_history: 'inspect_agent_session_history',
});

// Availability is not authority. These flags may narrow the voice interface;
// the controller, executor and worker still authorize every actual operation.
const UNAVAILABLE = Object.freeze({
  controllerAvailable: false,
  workerInspectionAvailable: false,
  managedExecutionAvailable: false,
  reasonCode: 'CONTROLLER_CAPABILITIES_UNAVAILABLE',
});

const REASON_CODES = new Set(['CONTROLLER_CAPABILITIES_UNAVAILABLE', 'CONTROLLER_HEALTH_TIMEOUT',
  'CONTROLLER_HEALTH_REJECTED', 'CONTROLLER_HEALTH_UNREACHABLE', 'VOICE_EXECUTION_LOCKED',
  'OWNER_HOST_RESOURCE_UNVERIFIED', 'OWNER_HOST_POOL_UNBOUNDED', 'OWNER_HOST_DISK_PRESSURE',
  'OWNER_HOST_RESOURCE_PRESSURE', 'OWNER_PLANE_UNAVAILABLE', 'OWNER_APPROVAL_LOCKED',
  'OWNER_SESSIONS_UNAVAILABLE']);
function capabilityReason(code) {
  return REASON_CODES.has(code) ? code : UNAVAILABLE.reasonCode;
}
function unavailableCapabilities(code) {
  const reasonCode = capabilityReason(code);
  return reasonCode === UNAVAILABLE.reasonCode ? UNAVAILABLE : Object.freeze({...UNAVAILABLE, reasonCode});
}

const TOOL_CAPABILITIES = Object.freeze({
  list_agent_windows: 'windows',
  list_owner_sessions: 'owner',
  inspect_owner_session: 'owner',
  request_owner_instruction: 'owner',
  get_owner_instruction: 'owner',
  get_owner_reply: 'owner',
  send_agent_message: 'managed',
  start_agent_task: 'managed',
  handoff_agent_session: 'managed',
  adopt_tmux_context: 'managed_and_worker',
  get_homelab_status: 'worker',
  list_directory: 'worker',
  read_text_file: 'worker',
  find_files: 'worker',
  git_status: 'worker',
  list_tmux_sessions: 'worker',
  inspect_tmux_pane: 'worker',
  inspect_agent_session_history: 'worker',
  get_latest_agent_session_message: 'worker',
  get_agent_activity: 'worker',
  continue_agent_session_history: 'worker',
  get_agent_task: 'local',
  list_agent_tasks: 'local',
  list_agent_sessions: 'local',
  get_voice_history: 'local',
  get_voice_usage: 'local',
  list_preferences: 'local',
  remember_preference: 'local',
  forget_preference: 'local',
  get_weather: 'local',
  end_call: 'local',
  // Voice cancellation only explains the independent star control.
  cancel_agent_task: 'local',
  list_runtime_sessions: 'composite',
  describe_runtime: 'composite',
  // No advertised readiness flag can promote these production-disabled paths.
  send_agent_session_message: 'disabled',
  start_privileged_action: 'disabled',
});

function toolCapability(name) {
  return Object.hasOwn(TOOL_CAPABILITIES, name) ? TOOL_CAPABILITIES[name] : 'disabled';
}

// Conversation selection is independent of backend readiness. In particular,
// a healthy managed executor must not switch a personal-session call to the
// legacy managed prompt, schema or decision transport.
function isOwnerSessionConversation(capabilities = UNAVAILABLE) {
  return capabilities.conversationMode === 'owner_sessions' ||
    (capabilities.ownerSessionsAvailable === true && capabilities.managedExecutionAvailable !== true);
}

function isToolAvailable(name, capabilities = UNAVAILABLE) {
  const controller = capabilities?.controllerAvailable === true;
  const worker = controller && capabilities?.workerInspectionAvailable === true;
  const managed = controller && capabilities?.managedExecutionAvailable === true;
  switch (toolCapability(name)) {
    case 'windows': return controller && isOwnerSessionConversation(capabilities) &&
      (capabilities.ownerSessionsAvailable === true || (capabilities.ownerSessionsAvailable === false &&
        capabilities.reasonCode === 'OWNER_HOST_RESOURCE_PRESSURE'));
    case 'owner': return controller && capabilities?.ownerSessionsAvailable === true;
    case 'local':
    case 'composite': return true;
    case 'worker': return worker && WORKER_INSPECTION_ACTIONS.includes(
      Object.hasOwn(INSPECTION_ACTIONS, name) ? INSPECTION_ACTIONS[name] : name);
    case 'managed': return managed;
    case 'managed_and_worker': return managed && worker;
    default: return false;
  }
}

function unavailableResult(name, capabilities = UNAVAILABLE) {
  const disabled = toolCapability(name) === 'disabled';
  const unsupported = toolCapability(name) === 'worker' && !isToolAvailable(name, {
    controllerAvailable: true, workerInspectionAvailable: true,
  });
  const locked = capabilities?.reasonCode === 'VOICE_EXECUTION_LOCKED';
  let code = 'CONTROLLER_CAPABILITIES_UNAVAILABLE';
  let message = 'The isolated controller capability is unavailable. Local voice history and saved session records remain available.';
  if (disabled) {
    code = 'PHONE_AUTHORITY_UNAVAILABLE';
    message = 'Production phone authority does not permit this operation.';
  } else if (unsupported) {
    code = 'WORKER_INSPECTION_UNSUPPORTED';
    message = 'The isolated worker does not export this inspection. It cannot inspect owner provider history or host/cluster state.';
  } else if (locked) {
    code = 'VOICE_EXECUTION_LOCKED';
    message = 'Agent work is emergency-locked. Local voice history and saved session records remain available.';
  } else if (toolCapability(name) === 'owner') {
    code = capabilityReason(capabilities?.reasonCode);
    message = code === 'OWNER_HOST_RESOURCE_PRESSURE'
      ? 'The host is busy. Session access is paused. No instruction was sent. You can ask about window markers.'
      : 'Session access is temporarily unavailable. No instruction was sent for this request. Please try again.';
  }
  return {
    success: false,
    available: false,
    code,
    message,
  };
}

function capabilitiesFromHealth(operator, executor) {
  // Only authenticated, scope-specific health responses count. Public /health
  // or a process being present is never sufficient. Unknown/legacy shapes fail
  // closed, as does a controller with the retired phone signer still installed.
  const safe = operator?.service === 'claude-api-server' &&
    ((operator?.phoneAuthority?.mode === 'read_only' &&
      operator?.phoneAuthority?.status === 'disabled_pending_independent_pbx_attester') ||
     (operator?.phoneAuthority?.mode === 'owner_session_approval' &&
      operator?.phoneAuthority?.status === 'independent_pbx_owner_configured' &&
      operator?.ownerSessions?.configured === true && operator?.ownerSessions?.protocol === 'independent-pbx-owner-v1') ||
     (operator?.phoneAuthority?.mode === 'owner_session_native' &&
      operator?.phoneAuthority?.status === 'native_owner_configured' &&
      operator?.ownerSessions?.configured === true &&
      operator?.ownerSessions?.deliveryPolicy === 'native-session-permissions-v1' &&
      operator?.ownerSessions?.protocol === 'independent-pbx-owner-v1')) &&
    operator?.approvalCapabilities?.verifierConfigured === false &&
    operator?.privilegedActions?.enabled === false &&
    operator?.privilegedActions?.proxyConfigured === false &&
    operator?.privilegedActions?.authConfigured === false &&
    operator?.authentication?.allActiveScopesConfiguredAndDistinct === true &&
    operator?.agentWorker?.enabled === true &&
    operator?.agentWorker?.hardened === true &&
    operator?.agentWorker?.legacySameUidEnabled === false &&
    operator?.workerSessionBroker?.enabled === true &&
    operator?.stateStorage?.enforced === true &&
    operator?.stateStorage?.admitted === true;
  if (!safe) return UNAVAILABLE;
  const locked = operator?.voiceExecution?.locked === true || operator?.executor?.panic?.locked === true;
  const worker = !locked && operator?.ready === true && operator?.status === 'ok' &&
    operator?.voiceExecution?.locked === false && operator?.executor?.panic?.locked === false &&
    operator?.workerSessionBroker?.ready === true;
  const managed = worker && executor?.service === 'claude-api-server' &&
    executor?.scope === 'executor' && executor?.ready === true && executor?.status === 'ready';
  return Object.freeze({
    controllerAvailable: true,
    workerInspectionAvailable: worker,
    managedExecutionAvailable: managed,
    ...(['owner_session_native', 'owner_session_approval'].includes(operator.phoneAuthority.mode)
      ? { conversationMode: 'owner_sessions' } : {}),
    ...(operator?.ownerSessions?.configured === true ? { ownerSessionsAvailable: !locked &&
      operator?.ownerSessions?.available === true && operator?.ownerSessions?.protocol === 'independent-pbx-owner-v1' } : {}),
    reasonCode: locked ? 'VOICE_EXECUTION_LOCKED'
      : operator?.ownerSessions?.configured === true && operator.ownerSessions.available !== true
        ? capabilityReason(operator.ownerSessions.reasonCode || 'OWNER_SESSIONS_UNAVAILABLE')
        : (managed ? null : UNAVAILABLE.reasonCode),
  });
}

async function readControllerCapabilities(agentBridge) {
  if (typeof agentBridge?.getRuntimeCapabilities !== 'function') return UNAVAILABLE;
  try {
    const value = await agentBridge.getRuntimeCapabilities();
    if (!value || value.controllerAvailable !== true) return unavailableCapabilities(value?.reasonCode);
    // Own immutable data only. Never retain a bridge response as a live alias.
    return Object.freeze({
      controllerAvailable: true,
      workerInspectionAvailable: value.workerInspectionAvailable === true,
      managedExecutionAvailable: value.managedExecutionAvailable === true,
      ...(value.conversationMode === 'owner_sessions' ? { conversationMode: 'owner_sessions' } : {}),
      ...(value.ownerSessionsAvailable !== undefined ? { ownerSessionsAvailable: value.ownerSessionsAvailable === true } : {}),
      reasonCode: value.reasonCode ? capabilityReason(value.reasonCode)
        : (value.managedExecutionAvailable === true ? null : UNAVAILABLE.reasonCode),
    });
  } catch {
    return UNAVAILABLE;
  }
}

module.exports = {
  UNAVAILABLE, TOOL_CAPABILITIES, capabilitiesFromHealth, isToolAvailable,
  readControllerCapabilities, toolCapability, unavailableResult,
  isOwnerSessionConversation,
  capabilityReason, unavailableCapabilities,
};
