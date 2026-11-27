# Когда появятся настоящие БС и СИ-23

Стенд уже повторяет боевую схему: Bridge **на БС**, MQTT/TLS, RU864. Меняется только железо.

1. На БС поставь ChirpStack Gateway Bridge, конфиг как `edge/chirpstack-gateway-bridge.toml`.
2. Сертификат БС: CN = Gateway ID (8 байт hex). CA — ваш, не учебный `pki/`.
3. Packet Forwarder БС шлёт Semtech UDP на `localhost:1700` этой же БС.
4. В ChirpStack заведи шлюз с тем же Gateway ID (`provision --gw …` или веб).
5. Каждое СИ-23: `python -m sibur_chirpstack add <DevEUI> --app sibur-sim --profile si-23-485-ru864 --app-key <из конфигуратора Вега>`.
6. В `polls.json` пропиши DevEUI и опросы как в конфигураторе.
7. На первом кадре проверь: регион RU864, класс C, FPort опроса, порядок байт размера кадра Вега.

`sim.py` на заводе не нужен. Остальное (ChirpStack, обвязка, адаптер) то же.
