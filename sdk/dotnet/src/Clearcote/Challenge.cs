using System.Text.Json;
using Microsoft.Playwright;

namespace Clearcote;

/// <see cref="Challenge.IsolatedEvaluateAsync{T}"/> could not run the function, or the function threw.
public sealed class IsolatedEvaluateException : Exception
{
    public IsolatedEvaluateException(string message, Exception? inner = null) : base(message, inner) { }
}

/// Read a page without the page seeing it, and wait for a full-page bot check to finish.
///
/// <para><c>page.EvaluateAsync</c> runs in the page's own JavaScript world, so every DOM call in it goes
/// through functions the page can replace. A full-page bot check (the interstitial shown before a site
/// loads) can do exactly that while it works: it swaps in its own <c>querySelector</c> /
/// <c>querySelectorAll</c>. A script that polls for the check's response field there
/// (<c>document.querySelector('[name=challenge-response]')</c>) is seen, and the check restarts until it
/// gives up. Measured 2026-12-24 on engine r79: that poll looped 9 of 9 runs; the same read in an
/// isolated world passed 3 of 3, and a page that is only waited on passed 9 of 9. Stock Playwright on
/// genuine Chrome behaves the same way.</para>
///
/// <para><see cref="IsolatedEvaluateAsync{T}"/> runs a function in an isolated world
/// (<see cref="IsolatedWorld"/>): the same DOM, its own untouched prototypes.
/// <see cref="WaitForChallengeAsync"/> waits there until the challenge page is gone. Neither clicks
/// anything: a check that asks for a click still asks for it.</para>
///
/// <para>Limits of an isolated world: it does not see the page's own JavaScript variables
/// (<c>window.foo</c> set by a page script), only the DOM; the main frame only; the argument and the
/// result are JSON values.</para>
///
/// <para>Mirrors sdk/python/clearcote/_challenge.py and sdk/node/src/challenge.ts.</para>
public static class Challenge
{
    /// 'c' the challenge page is showing, 'l' the document is still loading, 'n' neither. The marker is
    /// the challenge page's own loader script, which no passed page carries.
    internal const string State =
        "() => document.querySelector('script[src*=\"/cdn-cgi/challenge-platform/\"][src*=\"chl_page\"]')" +
        " ? 'c' : (document.readyState === 'loading' ? 'l' : 'n')";
    internal const double DefaultTimeoutMs = 30000;
    internal const int PollMs = 250;
    /// This many 'n' in a row: the reload after a pass shows an empty document first.
    internal const int ClearReads = 2;

    /// The expression IsolatedEvaluateAsync sends.
    internal static string Expression(string? fn, object? arg)
    {
        var (source, encoded) = Parts(fn, arg);
        return $"({source})({encoded})";
    }

    /// The function source and the JSON text of the argument that IsolatedEvaluateAsync sends.
    internal static (string Source, string ArgJson) Parts(string? fn, object? arg)
    {
        if (string.IsNullOrWhiteSpace(fn))
            throw new ArgumentException(
                "IsolatedEvaluateAsync: fn must be the source of a JavaScript function, for example \"() => document.title\"", nameof(fn));
        string encoded;
        try { encoded = JsonSerializer.Serialize(arg); }
        catch (Exception e) when (e is NotSupportedException or JsonException)
        {
            throw new ArgumentException("IsolatedEvaluateAsync: arg must be a JSON value", nameof(arg));
        }
        return (fn!, encoded);
    }

    /// The message of a script exception in a Runtime.evaluate answer, or null.
    internal static string? Thrown(JsonElement result)
    {
        if (result.ValueKind != JsonValueKind.Object || !result.TryGetProperty("exceptionDetails", out var d)) return null;
        if (d.ValueKind == JsonValueKind.Object)
        {
            if (d.TryGetProperty("exception", out var exc) && exc.ValueKind == JsonValueKind.Object)
            {
                if (exc.TryGetProperty("description", out var desc) && desc.ValueKind == JsonValueKind.String) return desc.GetString();
                if (exc.TryGetProperty("value", out var val)) return val.ToString();
            }
            if (d.TryGetProperty("text", out var text) && text.ValueKind == JsonValueKind.String) return text.GetString();
        }
        return "script error";
    }

    /// The caller's timeout in milliseconds.
    internal static double TimeoutMs(double? timeout)
    {
        if (timeout is not { } t) return DefaultTimeoutMs;
        if (double.IsNaN(t)) throw new ArgumentException("WaitForChallengeAsync: timeout must be a number of milliseconds", nameof(timeout));
        if (t < 0) throw new ArgumentException("WaitForChallengeAsync: timeout must be zero or a positive number of milliseconds", nameof(timeout));
        return t;
    }

    /// The pure part of WaitForChallengeAsync: feed it each reading, it says when to stop.
    internal sealed class Waiter
    {
        private readonly double _deadline;
        private int _clear;
        internal Waiter(double? timeout, double nowMs) => _deadline = nowMs + TimeoutMs(timeout);

        /// true: no challenge page. false: timed out. null: read again.
        internal bool? Done(string? state, double nowMs)
        {
            _clear = state == "n" ? _clear + 1 : 0;
            if (_clear >= ClearReads) return true;
            if (nowMs >= _deadline) return false;
            return null;
        }
    }

    /// Run <c>(fn)(arg)</c> in an isolated world of the page's main frame and return its JSON value as
    /// <typeparamref name="T"/>. <paramref name="fn"/> is the source of a JavaScript function (it may be
    /// async); <paramref name="arg"/> is one JSON-serialisable value. Throws
    /// <see cref="IsolatedEvaluateException"/> when the function throws or the page cannot be reached.
    public static async Task<T?> IsolatedEvaluateAsync<T>(this IPage page, string fn, object? arg = null)
    {
        var (source, argJson) = Parts(fn, arg);
        JsonElement result;
        try
        {
            result = await IsolatedWorld.For(page).EvaluateRawAsync(source, argJson).ConfigureAwait(false);
        }
        catch (Exception e)
        {
            throw new IsolatedEvaluateException($"IsolatedEvaluateAsync: the page could not be reached: {e.Message}", e);
        }
        if (Thrown(result) is { } thrown)
            throw new IsolatedEvaluateException($"IsolatedEvaluateAsync: the function threw: {thrown}");
        if (result.ValueKind != JsonValueKind.Object || !result.TryGetProperty("result", out var r)
            || r.ValueKind != JsonValueKind.Object || !r.TryGetProperty("value", out var value))
            return default;
        return value.Deserialize<T>();
    }

    /// Wait until the page is not showing a full-page bot check.
    /// Returns true as soon as no challenge page is showing (also when there never was one), false when
    /// one is still showing after <paramref name="timeout"/> ms (default 30000; 0 checks once). Reads
    /// only in an isolated world and clicks nothing. Call it after <c>GotoAsync</c> and before the first
    /// <c>EvaluateAsync</c>.
    public static async Task<bool> WaitForChallengeAsync(this IPage page, double? timeout = null)
    {
        var world = IsolatedWorld.For(page);
        var clock = System.Diagnostics.Stopwatch.StartNew();
        var waiter = new Waiter(timeout, 0);
        while (true)
        {
            var read = await world.EvaluateAsync(State).ConfigureAwait(false);
            var state = read is { ValueKind: JsonValueKind.String } s ? s.GetString() : null;
            if (waiter.Done(state, clock.Elapsed.TotalMilliseconds) is { } verdict) return verdict;
            await Task.Delay(PollMs).ConfigureAwait(false);
        }
    }
}
