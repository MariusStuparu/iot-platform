| Application                         | Port Description | Internal Port | Node Port        | Location      |
|-------------------------------------|------------------|---------------|------------------|---------------|
| API                                 | `http`           | `8000`        | `30800`          | `rpi5-server` |
| Dashboard                           | `http`           |               | `30880`          | `rpi5-server` |
| Archiver                            |                  |               |                  | `rpi5-server` |
| DB                                  | `postgres`       | `5432`        | `30801`          | `rpi5-server` |
| Ingester                            |                  |               |                  | `rpi5-server` |
| Garage                              | `s3-api`         | `3900`        | `61900`          | `beehive`     |
| Garage                              | `admin`          | `3903`        | `61903`          | `beehive`     |
| Mosquitto                           | `mqtt-internal`  | `1883`        | `30802`          | `rpi5-server` |
| Mosquitto                           | `mqtt-external`  | `1884`        | `30803`          | `rpi5-server` |
| Midea Bridge                        |                  | `8001`        | `30804`          | `rpi5-server` |
| Tado Local                          |                  | `4407`        | `30805`          | `rpi5-server` |
| Weather Bridge                      | `http`           | `8090`        | `30806`          | `rpi5-server` |
| ML Analyst                          |                  |               |                  | `rpi5-server` |
| DB DR                               | `postgres`       | `5432`        |                  | `beehive`     |
| Grafana                             |                  |               | `30807`          | `rpi5-server` |
| Prometheus                          |                  |               | `30808`          | `rpi5-server` |
| kube-state-metrics (beehive)        |                  | `8080`        | `61081`          | `beehive`     |
| node-exporter (beehive)             |                  | `9100`        | `61100`          | `beehive`     |
| kubernetes-dashboard (k3s built-in) |                  |               | `61080`          | `beehive`     |
| traefik (k3s built-in)              |                  |               | `61690`, `61952` | `beehive`     |