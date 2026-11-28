def classFactory(iface):
    from .plugin import ReferralPlugin
    return ReferralPlugin(iface)
