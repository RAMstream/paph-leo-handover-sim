"""A successful make-before-break handover, in three views of the same nodes."""
from matplotlib import rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle

from paph.materials._report_figures import _BLUE, _FIGURE_CM, _INK, _PLOT_STYLE, _SECONDARY


def _system_model() -> Figure:
    with rc_context(_PLOT_STYLE):
        width, height = _FIGURE_CM / 2.54 * 72, 218
        fig = Figure(figsize=(width / 72, height / 72))
        FigureCanvasAgg(fig)
        ax = fig.add_axes((0, 0, 1, 1), xlim=(0, width), ylim=(0, height))
        ax.set_axis_off()
        centers = [width * (i + .5) / 3 for i in range(3)]
        live = dict(color=_BLUE, linewidth=1.9)
        reserve = dict(color=_SECONDARY, linewidth=1.3, linestyle=(0, (3, 2)))
        for i, (c, title, status) in enumerate(zip(centers, ('准备', '确认', '恢复'),
                ('旧路服务，目标预留', '新关联已建立，交付中断', '新路开始服务'), strict=True)):
            left = i * width / 3 + 3
            ax.text(left, 212, 'abc'[i], va='top', color=_BLUE, weight='bold', fontsize=12)
            ax.text(left + 17, 212, title, va='top', weight='bold', fontsize=12)
            ax.text(left + 17, 194, status, va='top', color=_SECONDARY)
            ue, gw = (c, 85), (c, 158)
            for side, label in ((-1, '旧星'), (1, '目标星')):
                x, y = c + side * 39, 122
                if i == 0 or side == 1:
                    for xx, yy in (ue, gw):
                        pen = reserve if i == 0 and side == 1 else live
                        if i == 1:
                            # A break on each leg distinguishes the silent association
                            # from both a reserved path and an active service path.
                            for start, end in ((0, .38), (.62, 1)):
                                ax.plot([x + start * (xx-x), x + end * (xx-x)],
                                        [y + start * (yy-y), y + end * (yy-y)],
                                        color=_SECONDARY, linewidth=1.1)
                            mx, my = (x+xx)/2, (y+yy)/2
                            for off in (-1.6, 1.6):
                                ax.plot([mx-2+off, mx+2+off], [my+2, my-2] if yy < y else [my-2, my+2],
                                        color=_INK, linewidth=.9)
                        else:
                            ax.plot([x, xx], [y, yy], **pen)
                edge = _SECONDARY if i > 0 and side == -1 else _INK
                for dx, h, w in ((-9, 4, 5), (-3, 7, 6), (4, 4, 5)):
                    ax.add_patch(Rectangle((x+dx, y-h/2), w, h, facecolor='white', edgecolor=edge,
                                           linewidth=.95, zorder=3))
                ax.text(x + side * 8, y + 8, label, color=edge, ha='center', va='bottom')
            ax.plot(*gw, marker='s', markersize=6, markeredgewidth=1.1, color=_INK, markerfacecolor='white')
            ax.text(c, 166, '直连网关', ha='center', va='bottom')
            ax.plot(*ue, marker='o', markersize=6, markeredgewidth=1.1, color=_INK, markerfacecolor='white')
            ax.text(c, 78, '终端', ha='center', va='top')
            if i:
                xsep = i * width / 3
                ax.plot([xsep, xsep], [67, 207], linewidth=.5, color='#c6c6c6')
        for x, label, pen in ((5, '服务路径', live), (width/3+5, '准备预留', reserve)):
            ax.plot([x, x+23], [52, 52], **pen)
            ax.text(x+30, 52, label, va='center')
        x = 2 * width / 3 + 5
        ax.plot([x, x+8], [52, 52], color=_SECONDARY, linewidth=1.1)
        ax.plot([x+15, x+23], [52, 52], color=_SECONDARY, linewidth=1.1)
        for d in (9, 13):
            ax.plot([x+d-1.5, x+d+1.5], [49.7, 54.3], color=_INK, linewidth=.9)
        ax.text(x+30, 52, '确认中断', va='center')
        ax.plot([3, width-3], [37, 37], linewidth=.7, color=_INK)
        ax.text(5, 20, '每交付 x bit', fontsize=11, weight='bold', va='center')
        ax.text(width/3 + 5, 20, '卫星扣减  x/R  秒', fontsize=11, va='center')
        ax.text(2*width/3 + 5, 20, '网关扣减  x  bit', fontsize=11, va='center')
        return fig
