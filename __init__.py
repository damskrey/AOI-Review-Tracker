def classFactory(iface):
    from .plugin import AoiReviewPlugin
    return AoiReviewPlugin(iface)
