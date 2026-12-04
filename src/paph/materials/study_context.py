"""Published network studies for context, never inputs to the paired estimates."""


def write_study_context(w):
    w.h('低轨网络研究中的四种观测对象', 2)
    w.p('Hypatia 将公开星座设计转换为包级网络仿真，追踪数据包的端到端路径与拥塞。',
        source=('Kassing 等，IMC 2020，§1', 'https://doi.org/10.1145/3419394.3423635'))
    w.p('StarryNet 让应用在随轨道变化的网络仿真环境中运行，可观察应用与网络栈的行为。',
        source=('Lai 等，NSDI 2023，摘要', 'https://www.usenix.org/conference/nsdi23/presentation/lai-zeqi'))
    w.p('LEOCraft 比较不同星座设计的轨迹与网络拓扑。',
        source=('Basak 等，USENIX ATC 2025，摘要', 'https://www.usenix.org/conference/atc25/presentation/basak'))
    w.p('LEOScope 通过志愿节点测量真实卫星接入。',
        source=('Fadaei 等，SIGCOMM CCR 55(2)，2025，摘要', 'https://doi.org/10.1145/3750832.3750835'))
