'use strict';

const fs = require('node:fs');
const { performance } = require('node:perf_hooks');
const { protectedRead, loadOwnerAuthority } = require('./owner-authority-config');
const { createOwnerSessionProxy } = require('./owner-session-proxy');
const { createPbxAttesterProxy } = require('./pbx-attester-http');
const { OwnerApprovalStore } = require('./owner-approval-coordinator');
const { OwnerNativeCoordinator, NATIVE_DELIVERY_POLICY } = require('./owner-native-coordinator');
const { createOwnerPhoneApi } = require('./owner-phone-api');
const { assertOwnerHostHeadroom } = require('./owner-session-admission');
const { sessionError } = require('./owner-session-endpoint');
const ENABLE = '/etc/teleagent/controller/OWNER_SESSION_ENABLE';

const HEALTH_REASONS = new Set(['OWNER_HOST_RESOURCE_UNVERIFIED', 'OWNER_HOST_POOL_UNBOUNDED',
  'OWNER_HOST_DISK_PRESSURE', 'OWNER_HOST_RESOURCE_PRESSURE', 'OWNER_PLANE_UNAVAILABLE',
  'OWNER_APPROVAL_LOCKED']);

function ownerSessionHealth(assertAvailable) {
  const configured = { configured: true, protocol: 'independent-pbx-owner-v1',
    deliveryPolicy: NATIVE_DELIVERY_POLICY };
  try { assertAvailable(); return { ...configured, available: true }; }
  catch (error) {
    // Configuration survives an outage; availability never does. Keep private
    // exception details out of the authenticated health response and audit.
    return { ...configured, available: false, reasonCode: HEALTH_REASONS.has(error?.code)
      ? error.code : 'OWNER_SESSIONS_UNAVAILABLE' };
  }
}

// Cached readiness never contacts native agents. One bounded probe at a time;
// a failed, stale or mismatched response withdraws the phone capability.
class OwnerPlaneReadiness {
  constructor({ broker, attester, epoch, now = () => performance.now(), deliveryPolicy = null }) {
    this.broker = broker; this.attester = attester; this.epoch = epoch; this.now = now;
    this.deliveryPolicy = deliveryPolicy;
    this.checkedAt = -Infinity; this.attemptedAt = -Infinity; this.ready = false; this.pending = null;
  }
  available() { return this.ready && this.now() - this.checkedAt < 30000; }
  refresh() {
    if (this.pending) return this.pending;
    if (this.now() - this.attemptedAt < 5000) return Promise.resolve(this.available());
    this.attemptedAt = this.now();
    const started = this.attemptedAt;
    this.pending = (async () => {
      try {
        for (const plane of [this.broker, this.attester]) {
          const status = await plane.health();
          if (status?.ready !== true || status.epoch !== this.epoch ||
              status.protocol !== 'independent-pbx-owner-v1') throw sessionError('OWNER_PLANE_UNAVAILABLE');
          if (plane === this.broker && this.deliveryPolicy && status.deliveryPolicy !== this.deliveryPolicy) {
            throw sessionError('OWNER_PLANE_UNAVAILABLE');
          }
        }
        this.checkedAt = started; this.ready = true;
      } catch { this.ready = false; }
      finally { this.pending = null; }
      return this.available();
    })();
    return this.pending;
  }
}

function createOwnerControllerRuntime({ db, assertUnlocked }) {
  if (!fs.existsSync(ENABLE)) return null;
  const authority = loadOwnerAuthority('controller');
  const enabled = protectedRead(ENABLE);
  if (enabled !== `${authority.epoch}\n`) throw sessionError('OWNER_AUTHORITY_ENABLE_INVALID');
  let closing = false;
  const assertConfiguration = (metadataOnly = false) => {
    if (closing || protectedRead(ENABLE) !== enabled) throw sessionError('OWNER_APPROVAL_LOCKED');
    authority.assertCurrent(); assertOwnerHostHeadroom({metadataOnly});
  };
  const broker = createOwnerSessionProxy();
  const attester = createPbxAttesterProxy();
  const readiness = new OwnerPlaneReadiness({ broker, attester, epoch: authority.epoch,
    deliveryPolicy: NATIVE_DELIVERY_POLICY });
  const assertAdmission = () => {
    assertConfiguration(); assertUnlocked();
    if (!readiness.available()) throw sessionError('OWNER_PLANE_UNAVAILABLE');
  };
  const coordinator = new OwnerNativeCoordinator({ store: new OwnerApprovalStore(db),
    broker, attester, assertAdmission });
  const api = createOwnerPhoneApi({ broker, coordinator, assertUnlocked: assertAdmission,
    assertWindowRead() {
      assertConfiguration(true); assertUnlocked();
      if (!readiness.available()) throw sessionError('OWNER_PLANE_UNAVAILABLE');
    } });
  return { api, coordinator, async start() {
      authority.assertCurrent(); await readiness.refresh(); await coordinator.recover();
    },
    refreshHealth: () => readiness.refresh(),
    // Local operator recovery checks the owner locks separately from the global
    // phone lock it is about to clear. A global panic is not its own unlock gate.
    recoveryReady() {
      try { assertConfiguration(); coordinator.store.assertUnlocked(); return readiness.available(); }
      catch { return false; }
    },
    health() {
      return ownerSessionHealth(() => { assertAdmission(); coordinator.store.assertUnlocked(); });
    },
    async close() {
      closing = true;
      // Pending arms cannot send after shutdown starts; dispatching work remains
      // recoverable through the broker receipt. Do not panic unrelated agents.
      for (const id of coordinator.active.keys()) coordinator.cancel(id);
      await Promise.allSettled([...coordinator.active.values()]);
    },
  };
}
module.exports = { createOwnerControllerRuntime, OwnerPlaneReadiness, ownerSessionHealth };
