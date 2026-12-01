#!/bin/sh
# Generate password file from env vars if provided
set -e

if [ -n "$MOSQUITTO_USER" ] && [ -n "$MOSQUITTO_PASSWORD" ]; then
    mosquitto_passwd -b -c /mosquitto/config/passwd "$MOSQUITTO_USER" "$MOSQUITTO_PASSWORD"
    chmod 644 /mosquitto/config/passwd
    echo "Mosquitto password file generated for user: $MOSQUITTO_USER"
else
    # Ensure the passwd file exists (even if empty) so Mosquitto doesn't fail
    touch /mosquitto/data/passwd
    chmod 644 /mosquitto/config/passwd
    echo "Warning: MOSQUITTO_USER/MOSQUITTO_PASSWORD not set, external auth disabled"
fi

exec mosquitto -c /mosquitto/config/mosquitto.conf
