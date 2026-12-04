"""Published network studies for context, never inputs to the paired estimates."""


def write_study_context(w):
    w.h('四种研究对象：路径、网络栈、拓扑与实网接入', 2)
    w.p('Hypatia 将公开星座设计转换为包级网络仿真，可追踪端到端路径与拥塞。本文固定可达几何，追踪每次业务交付对卫星和网关两份预算的扣减。',
        source=('Kassing 等，IMC 2020，§1', 'https://doi.org/10.1145/3419394.3423635'))
    w.p('StarryNet 让应用在随轨道变化的网络仿真环境中运行。本文按离散步长产生业务队列，观测量为交付、丢弃、等待与计算用时。',
        source=('Lai 等，NSDI 2023，摘要', 'https://www.usenix.org/conference/nsdi23/presentation/lai-zeqi'))
    w.p('LEOCraft 比较星座轨迹和拓扑设计。本文让六种策略面对同一批链路机会和负载，测试的是服务分配。',
        source=('Basak 等，USENIX ATC 2025，摘要', 'https://www.usenix.org/conference/atc25/presentation/basak'))
    w.p('LEOScope 通过志愿节点测量真实卫星接入。本文两段 TLE 测试观测的是给定轨道下的模拟服务；天气、容量和确认时延由模型指定。',
        source=('Fadaei 等，SIGCOMM CCR 55(2)，2025，摘要', 'https://doi.org/10.1145/3750832.3750835'))
