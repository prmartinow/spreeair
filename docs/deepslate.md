# Optional Deepslate hosted tool

Use this bridge only for synthetic hotline rehearsals. It follows the public [tool webhook contract](https://docs.deepslate.eu/api-reference/tool-webhooks). Verify that the event assistant permits custom tools and static authorization headers. Tests use an in-process fake and make no provider calls.

## Connect a rehearsal later

1. Keep the route disabled by leaving `SPREEAIR_WEBHOOK_SECRET` unset. To enable it, supply a fresh random bearer secret through the environment and restart the app. Use a separate rehearsal secret, never a provider API key.
2. On an approved HTTPS deployment, expose only `POST /integrations/deepslate` to the provider. Keep the local demo private. Do not log request bodies, phone numbers or authorization headers.
3. On the inbound Assistant, open **LLM Extensions**, add a `tool_webhook` called `spreeair_turn`, select POST and enter that HTTPS URL. Set the static `Authorization` header to the word `Bearer`, a space and the same secret. Keep the secret out of the prompt.
4. Use this function schema. The REST API takes the schema serialized as a JSON string inside the extension parameters.

```json
{
  "name": "spreeair_turn",
  "description": "Get the next spoken reply for the passenger's latest complete turn.",
  "parameters": {
    "type": "object",
    "properties": {
      "utterance": {
        "type": "string",
        "description": "Just the passenger's latest complete words, including corrections and conditions.",
        "minLength": 1,
        "maxLength": 1000
      }
    },
    "required": ["utterance"],
    "additionalProperties": false
  }
}
```

## Instructions for the voice assistant

> Greet the passenger as SpreeAir's virtual assistant. Once the passenger finishes a turn, call spreeair_turn once with their words, including interruptions, corrections and qualifications. Pause for the result. Speak the returned reply faithfully. Let the passenger interrupt. Never invent flights, commitments, transfer status or receipts. If the tool fails, explain that the outcome is unverified and suggest human help. Never promise a successful transfer.

## Trust boundary

Deepslate adds the call ID, session ID and transport. The bridge scopes a synthetic call to the provider and both IDs. It passes only that key and the utterance to the rehearsal handler, and returns only the spoken reply as plain text. Repeated deliveries reach the handler again. The IDs identify a call and provide no per-turn deduplication.

The voice model chooses whether to call the tool and supplies the utterance. This text is insufficient evidence of passenger identity or consent. The handler must refuse booking changes based on it and route consequential decisions to human review. The bridge cannot guarantee what the model says. Deepslate gives the model a generic error for non-success HTTP responses.

After the rehearsal, remove the extension, unset the secret and restart the app.
