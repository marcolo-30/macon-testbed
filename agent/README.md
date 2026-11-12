Pon aquí el código del agente. Contrato con el testbed (variables de entorno):
XMPP_SERVER, XMPP_DOMAIN, OTLP_ENDPOINT, RESULTS_DIR (/results), KUBECONFIG.
Con SPADE: `await agent.start(auto_register=True)` y `verify_security=False` en el testbed.
