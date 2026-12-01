FROM eclipse-mosquitto:2
COPY mosquitto/config/mosquitto.conf /mosquitto/config/mosquitto.conf
COPY mosquitto/entrypoint.sh /mosquitto/entrypoint.sh
RUN chmod +x /mosquitto/entrypoint.sh
ENTRYPOINT ["/mosquitto/entrypoint.sh"]
