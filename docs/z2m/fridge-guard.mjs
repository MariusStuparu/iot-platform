// Keeps the fridge plug switched on: if its relay reports OFF, send ON after a short delay.
const FRIENDLY_NAME = 'fridge';
const ON_DELAY_MS = 5_000;       // wait before the first ON, so the compressor isn't power-cycled instantly
const RETRY_DELAY_MS = 30_000;   // re-check after each attempt
const MAX_ATTEMPTS = 3;          // per OFF event, then give up and log

export default class FridgeGuard {
    constructor(zigbee, mqtt, state, publishEntityState, eventBus,
                enableDisableExtension, restartCallback, addExtension, settings, logger) {
        this.mqtt = mqtt;
        this.state = state;
        this.eventBus = eventBus;
        this.logger = logger;
        this.timer = null;   // non-null for the whole OFF → ON sequence, so overlapping OFFs are ignored
    }

    start() {
        this.eventBus.onStateChange(this, (data) => {
            if (!data.entity.isDevice() || data.entity.name !== FRIENDLY_NAME) return;
            if (data.update?.state !== 'OFF' || this.timer) return;
            this.logger.warning(`FridgeGuard: ${FRIENDLY_NAME} reported OFF, switching back ON in ${ON_DELAY_MS / 1000}s`);
            this.schedule(data.entity, 1, ON_DELAY_MS);
        });
    }

    schedule(device, n, delayMs) {
        this.timer = setTimeout(async () => {
            // Switched back on in the meantime (by hand, or by the previous attempt) — done.
            if (this.state.get(device)?.state !== 'OFF') {
                this.timer = null;
                return;
            }
            if (n > MAX_ATTEMPTS) {
                this.logger.error(`FridgeGuard: ${FRIENDLY_NAME} still OFF after ${MAX_ATTEMPTS} attempts`);
                this.timer = null;
                return;
            }
            try {
                await this.mqtt.publish(`${FRIENDLY_NAME}/set`, JSON.stringify({state: 'ON'}),
                    {skipReceive: false});
            } catch (error) {
                this.logger.error(`FridgeGuard: ON attempt ${n} failed: ${error}`);
            }
            this.schedule(device, n + 1, RETRY_DELAY_MS);
        }, delayMs);
    }

    async stop() {
        clearTimeout(this.timer);
        this.timer = null;
        this.eventBus.removeListeners(this);
    }
}
