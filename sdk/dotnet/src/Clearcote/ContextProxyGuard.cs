using System.Reflection;
using System.Runtime.ExceptionServices;
using Microsoft.Playwright;

namespace Clearcote;

/// <summary>
/// A browser launched without a proxy whose WebRTC carries this machine's own IP. That holds for the whole
/// browser, so a context or page with its own proxy would show it too: asking for one throws instead.
/// Everything else goes to the browser unchanged.
/// </summary>
public class ContextProxyGuard : DispatchProxy
{
    private IBrowser _target = null!;

    /// No proxy at launch, and the WebRTC IP is the one the lookup found for this machine.
    internal static bool Applies(LaunchOptions o, GeoIp.GeoipApplied geo)
        => string.IsNullOrEmpty(o.Proxy?.Server) && geo.AutoWebrtcIp && !string.IsNullOrEmpty(o.WebrtcIp);

    internal static IBrowser Wrap(IBrowser browser)
    {
        var p = Create<IBrowser, ContextProxyGuard>();
        ((ContextProxyGuard)(object)p)._target = browser;
        return p;
    }

    protected override object? Invoke(MethodInfo? targetMethod, object?[]? args)
    {
        ArgumentNullException.ThrowIfNull(targetMethod);
        var proxy = args is { Length: > 0 }
            ? args[0] switch
            {
                BrowserNewContextOptions c => c.Proxy,
                BrowserNewPageOptions g => g.Proxy,
                _ => null,
            }
            : null;
        if (!string.IsNullOrEmpty(proxy?.Server))
            throw new InvalidOperationException(
                "clearcote: this browser was launched without a proxy, so WebRTC shows this machine's own IP in every " +
                "context, also in one with its own proxy. Launch with ProxyPerContext = true to use a proxy per " +
                "context (WebRTC then gives no address), or set Proxy on the launch options.");
        try { return targetMethod.Invoke(_target, args); }
        catch (TargetInvocationException e) when (e.InnerException is not null)
        {
            ExceptionDispatchInfo.Capture(e.InnerException).Throw();
            throw;
        }
    }
}
