# API Reference

Base URL: `http://localhost:8000`

## Authentication

All endpoints (except `/health` and `/api/v1/auth/*`) require the `X-User-Id` header with a valid user UUID obtained after OAuth authentication.

---

## POST /api/v1/query

Execute a natural language query across Google Workspace.

### Request

```json
{
  "query": "Cancel my Turkish Airlines flight",
  "conversation_id": "optional-uuid-to-continue-conversation"
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| query | string | Yes | Natural language query (1-2000 chars) |
| conversation_id | UUID | No | Continue an existing conversation |

### Response

```json
{
  "conversation_id": "a1b2c3d4-...",
  "query": "Cancel my Turkish Airlines flight",
  "response": "I found your Turkish Airlines booking (TK1234) in an email from Oct 15.\n✓ Calendar event \"Istanbul → NYC Flight\" on Nov 5 at 10:30 AM\n✓ Drafted cancellation email to support@turkishairlines.com\nWould you like me to send it?",
  "actions_taken": [
    {
      "service": "gmail",
      "action": "search_emails",
      "status": "success",
      "details": {"items": [{"subject": "Turkish Airlines Booking Confirmation", "email_id": "..."}]}
    },
    {
      "service": "gcal",
      "action": "search_events",
      "status": "success",
      "details": {"items": [{"title": "Istanbul → NYC Flight", "start_time": "2024-11-05T10:30:00Z"}]}
    },
    {
      "service": "gmail",
      "action": "draft_email",
      "status": "success",
      "details": {"draft_id": "...", "to": "support@turkishairlines.com"}
    }
  ],
  "is_ambiguous": false,
  "clarification_needed": null,
  "provider_used": "openai"
}
```

### Error Responses

| Status | Description |
|--------|-------------|
| 400 | Invalid request body |
| 404 | User not found |
| 422 | Missing X-User-Id header |
| 429 | Rate limit exceeded (100 req/hr) |

---

## GET /api/v1/auth/google

Initiates Google OAuth2 flow. Redirects the user to Google's consent screen.

### Response

`302 Redirect` to Google OAuth2 consent URL.

---

## GET /api/v1/auth/google/callback

OAuth2 callback handler. Google redirects here after user grants consent.

### Query Parameters

| Param | Type | Description |
|-------|------|-------------|
| code | string | Authorization code from Google |
| state | string | CSRF state token |

### Response

```json
{
  "message": "Authentication successful",
  "user_id": "a1b2c3d4-...",
  "email": "user@gmail.com"
}
```

---

## POST /api/v1/sync/trigger

Manually trigger background sync of Google Workspace data.

### Request

```json
{
  "services": ["gmail", "gcal", "drive"]
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| services | string[] | No | Services to sync (defaults to all three) |

### Response

```json
{
  "message": "Sync triggered",
  "task_ids": {
    "gmail": "celery-task-id-1",
    "gcal": "celery-task-id-2",
    "drive": "celery-task-id-3"
  }
}
```

---

## GET /api/v1/sync/status

Get sync status for each Google Workspace service.

### Response

```json
{
  "services": [
    {
      "service": "gmail",
      "last_synced_at": "2024-01-15T10:30:00Z",
      "items_count": 147,
      "status": "synced"
    },
    {
      "service": "gcal",
      "last_synced_at": "2024-01-15T10:30:00Z",
      "items_count": 42,
      "status": "synced"
    },
    {
      "service": "drive",
      "last_synced_at": null,
      "items_count": 0,
      "status": "never"
    }
  ]
}
```

---

## WebSocket /api/v1/ws

Real-time progress updates during query execution.

### Connection

```
ws://localhost:8000/api/v1/ws?user_id=YOUR_USER_ID
```

### Messages (Server → Client)

```json
{
  "event": "step_start",
  "step_id": "step_1",
  "data": {"action": "search_emails", "service": "gmail"}
}
```

```json
{
  "event": "step_complete",
  "step_id": "step_1",
  "data": {"status": "success", "error": null}
}
```

```json
{
  "event": "layer_start",
  "step_id": "Layer 0",
  "data": {"steps": ["step_1", "step_2"]}
}
```

---

## GET /health

Health check endpoint.

### Response

```json
{"status": "ok"}
```

---

## Rate Limits

- 100 queries per user per hour (sliding window)
- Returns `429 Too Many Requests` when exceeded
- Google API quotas handled internally with retry + backoff
