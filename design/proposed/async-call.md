# Async endpoints with logic

Dec 19, 2026 · proposal, not reviewed; sixth in the [roadmap](roadmap.md)

Sync endpoints can be
[generators](../implemented/bodies.md#generator-full-control-over-request-and-response)
that yield requests. [Async clients](../implemented/async.md#the-two-forms) have nothing like
it. This is only about endpoints that somebody writes by hand, because generated code has no
bodies.

Async endpoints would get an object that sends, and an ordinary body:

```python
@GET("/report/{report_id}", deadline=300)
async def report(self, report_id: int, *, call: AsyncCall = INJECTED) -> Report:
    """Wait until the report is ready, and return it."""
    response = await call.send()
    while response.status_code == 202:
        await response.wait(default=1)
        response = await call.send()
    return response.parse(Report)
```

- `call.request` is the finished request, which can be changed. `call.send()` sends it, or
  another request given as an argument.
- All sends share the deadline of the endpoint, as in a generator.
- The status is not checked until `parse()`. The body has been read by then, so `parse()`
  needs no `await`.
- Sending again closes the previous response, and so does leaving the method.
- The result type is the real one, not `Generator[Request, Response, Report]`.
- The parameter `call` says that the body is meant to run. Without it, a body that is not
  empty is an error, as today.
- The result cannot be a stream.

Sync clients would not get `call`. It would add nothing that generators cannot do, and there
would be two ways to write the same endpoint.

Until this exists, a plain `async def` method can call other endpoints. Those do not share a
deadline, but `asyncio.timeout()` around them has the same effect.

The `call` object has not been tried at run time.
