---
schema: 1
domain: k8s-service
scope: oss
components: [apiserver, endpointslice-controller, kubelet, kube-proxy, 集群DNS]
symptoms: [Service 访问不通, Service 没有后端, 后端列表为空, 滚动更新期间流量中断, 只有部分 Pod 收到流量, targetPort 配错, selector 写错]
error_codes: ["ready", "serving", "terminating", "publishNotReadyAddresses", "internalTrafficPolicy", "externalTrafficPolicy"]
versions: ["链路版本无关（Kubernetes v1.26+ 端点条件稳定）", "上游依据：v1.32 至 v1.34 文档"]
envs: [集群内客户端, 集群外客户端]
aliases: [Service, svc, 服务, EndpointSlice, Endpoints, ClusterIP, NodePort, LoadBalancer, headless, 无头服务, 选择器]
status: active
confidence: observed-once
evidence:
  - run: Kubernetes 文档「EndpointSlices」（kubernetes.io v1.32 至 v1.34）
    what: ready、serving、terminating 三条件定义与关系；代理通常忽略 terminating 端点，全部端点都在终止时可继续路由到同时 serving 且 terminating 的端点；publishNotReadyAddresses 为 true 时 ready 恒 true；EndpointSlice 经 service-name 标签与属主引用归属 Service
    covers: [资源匹配关系 R3, 资源匹配关系 R4, 逐环节排查 L4, 异常归因速查]
  - run: Kubernetes API 参考 Service 字段说明（经 OpenShift REST API 文档与客户端库文档转载取得）
    what: selector 为空表示端点由外部进程管理；targetPort 字符串按具名端口在目标 Pod 容器端口查找，未指定取 port；clusterIP 为 None 即 headless；internalTrafficPolicy 为 Local 时无本机端点则丢弃；externalTrafficPolicy 为 Local 保留客户端源 IP
    covers: [资源匹配关系 R1, 资源匹配关系 R2, 资源匹配关系 R5, 资源匹配关系 R6, 逐环节排查 L1, 逐环节排查 L2, 逐环节排查 L3]
  - run: kind 多节点集群（kind v0.33.0，server v1.37.0，1 control-plane + 2 worker）运行时观测：3 副本 httpd Pod + ClusterIP Service，采集 EndpointSlice、集群内 nslookup 与经 Service port-forward 的 HTTP 请求
    what: EndpointSlice 的 endpoints 含 ready/serving/terminating 条件字段，3 个端点分布在 control-plane 与 worker2 两个节点；集群内 nslookup 将测试 Service 名解析到其 ClusterIP；经 Service 转发的 HTTP 请求返回 ok。headless 与流量策略字段未观测
    covers: [资源匹配关系 R1, 资源匹配关系 R3, 资源匹配关系 R4, 资源匹配关系 R5, 控制面下发路径 P2, 逐环节排查 L1, 逐环节排查 L2]

source: Kubernetes 官方文档（EndpointSlices、Service API 字段说明）
related: [oss/kube-proxy.md, oss/k8s-dns.md, oss/k8s-pod.md, oss/k8s-network.md]
---

# Service 排查参考

## 是什么
- **一句话定位**：给一组 Pod 提供稳定入口的抽象；Kubernetes 自己只管到「Service → EndpointSlice → 后端 Pod 地址」，之后由各节点代理把流量转到这些地址。
- **解决什么问题**：Pod 地址会变，Service 用 selector 圈定后端，控制面维护后端列表，客户端只认一个稳定名字或虚拟 IP。
- **谁在用、从哪进来**：集群内客户端经 ClusterIP 或 DNS 名访问；集群外经 NodePort、LoadBalancer 或 externalIPs；Ingress、Gateway 的后端也是 Service 或其端点。
- **边界（不负责什么）**：规则如何落到节点（iptables/IPVS/nftables）见 kube-proxy排查参考；名字如何解析见 k8s-dns排查参考；七层路由见 Ingress/GatewayAPI排查参考。
- **形态与版本**：纯 API 对象加控制面逻辑，链路版本无关；依据文档 v1.32 至 v1.34。
- **术语**：
  - EndpointSlice —— 记录 Service 当前后端地址与状态的对象，一个 Service 可有多个
  - 端点条件 —— ready / serving / terminating，描述后端能否接流量
  - headless —— clusterIP 为 None，没有虚拟 IP

## 软件原理（为什么这样设计）
- Service 不直接持有后端地址，而是让控制面把 selector 命中的 Pod 写进 EndpointSlice——所以「对象在但后端空」几乎总是 selector 或端点条件问题，不是 Service 本身坏了。
- 后端是否可接流量由端点三条件表达而非单一布尔：serving 对应 Pod Ready，terminating 在 Pod 收到删除时间戳时置位，ready 约等于 serving 且非 terminating。滚动更新期间短暂出现 terminating 是设计行为。
- 代理通常忽略 terminating 端点；全部端点都在终止时例外地继续路由，避免更新期间整体断流——这解释了「更新时还有流量打到旧 Pod」不是 bug。
- 虚拟 IP 只是集群内的一个地址，转发规则由各节点代理生成——所以「配置对但个别节点不通」指向数据面而非控制面。
- trafficPolicy 决定分发范围：Local 只用本机端点（没有就丢），Cluster 会第二跳并改写源 IP——「源 IP 丢失」「部分节点不通」都从这里归因。

## 组件与架构
```mermaid
flowchart LR
  U["用户声明 Service"] --> API["apiserver"]
  API --> EC["EndpointSlice 控制器"]
  POD["Pod 与 Ready 状态"] --> EC
  EC --> ES["EndpointSlice"]
  ES --> PX["各节点服务代理"]
  API --> PX
  PX --> NODE["节点转发规则"]
  CLI["客户端"] --> NODE
  NODE --> POD
```
| 组件 | 角色 | 职责 | 部署位置 / 形态 | 如何找到 |
|---|---|---|---|---|
| apiserver | 控制面 | 存 Service 与 EndpointSlice | 控制面 | Service 对象的 clusterIP 字段 |
| EndpointSlice 控制器 | 控制面 | 按 selector 汇集 Pod 地址与状态写入 EndpointSlice | kube-controller-manager 内〔待复核〕 | EndpointSlice 的 managed-by 标签 |
| 服务代理（通常 kube-proxy） | 数据面 | 监听 Service 与 EndpointSlice 生成节点转发规则 | 每节点 | 见 kube-proxy排查参考 |
| 自管端点实体 | 外部依赖 | 为无选择器 Service 创建 EndpointSlice | 视情况 | managed-by 取值不同于官方控制器 |

## 正常链路（请求怎么走 / 正常行为）
### 资源匹配关系
| 编号 | 资源 A.字段 | → | 资源 B.字段 | 匹配规则 | 对不上时的表现 |
|---|---|---|---|---|---|
| R1 | Service.spec.selector | → | Pod.metadata.labels | 键值全匹配的 Pod 成为后端；selector 为空时 Kubernetes 不管理端点 | selector 写错或为空又无人登记：EndpointSlice 无端点 |
| R2 | Service.spec.ports[].targetPort | → | Pod 容器端口（数字或具名） | 数字直接用；字符串按具名端口查找；不写取 port | 具名端口不存在或与实际监听不符：有后端地址但连不上 |
| R3 | Service | → | EndpointSlice | 经 kubernetes.io/service-name 标签与属主引用关联 | 找不到对应 EndpointSlice：Service 没有后端 |
| R4 | Pod Ready 与删除时间戳 | → | 端点 serving、terminating、ready | serving 对应 Ready；terminating 在删除时间戳时置位；ready ≈ serving 且非 terminating | Pod 未 Ready：端点不作为可用后端 |
| R5 | Service.spec.clusterIP | → | 虚拟 IP | 有 IP 经代理转发；None 为 headless，不经代理 | headless 却期望固定 IP：拿不到，DNS 返回 Pod 地址列表 |
| R6 | 流量策略字段 | → | 节点分发范围 | internalTrafficPolicy=Local 无本机端点则丢；externalTrafficPolicy=Local 保留源 IP、只在本机有端点时服务 | 无本机端点：流量被丢；Cluster 策略源 IP 不保留〔待复核〕 |

### 流量走向（或生命周期）
```mermaid
flowchart LR
  C["集群内客户端"] -->|L1| V["ClusterIP 与端口"]
  V -->|L2| P["后端 Pod 与 targetPort"]
  X["集群外客户端"] -->|L3| N["NodePort 或 LB 或 externalIPs"]
  N -->|L4| V
```
| 环节 | 起点 → 终点 | 做什么 | 依据 | 同步/异步与默认行为 |
|---|---|---|---|---|
| L1 | 客户端 → 虚拟 IP | 访问 ClusterIP:port 或经 DNS 解析到它 | R5 | headless 无此环节，DNS 直接返回 Pod 地址 |
| L2 | 虚拟 IP → 后端 Pod | 节点规则选一个可用端点转到 Pod IP:targetPort | R1 R2 R4 R6 | sessionAffinity 默认 None |
| L3 | 集群外 → 节点或 LB | 外部流量从 NodePort/LB/externalIPs 进入节点 | R6 | 分发范围受 externalTrafficPolicy 控制 |
| L4 | 节点 → Service 转发 | 进入节点后按集群内相同规则转发 | R4 R6 | Local 策略只转给本机端点 |

### 控制面下发路径
| 环节 | 做什么 | 依据 |
|---|---|---|
| P1 | 用户创建或修改 Service，apiserver 保存并分配 ClusterIP〔待复核〕 | R1 R2 R5 |
| P2 | EndpointSlice 控制器监听 Service 与 Pod，按 selector 汇集地址写入 EndpointSlice | R1 R3 R4 |
| P3 | 节点服务代理监听变化，更新本机转发规则 | R3 R4 R6 |

### 正常表现（健康基线）
- selector 命中预期数量的 Pod，EndpointSlice 端点数与 Ready Pod 数一致。
- 端点 serving 为 true、terminating 为 false；滚动更新期间短暂 terminating 属正常。
- targetPort 与 Pod 进程实际监听端口一致。

## 使用流程（怎么复现、从哪进）
- **正常使用**：客户端按 Service 名或 ClusterIP:port 访问；集群外走 NodePort/LB/externalIPs。
- **复现入口**：按使用方法发起访问即可暴露该类症状——「访问不通」直接从 L1 看解析与虚拟 IP，「后端为空」从 P2 看 selector 与端点条件。个别节点不通需从该节点数据面看，不是复现步骤而是定位线索。

## 逐环节排查（沿链路对照）
- **P1 声明 Service**
  - 正常：对象创建成功，需要虚拟 IP 的有 clusterIP。
  - 异常：clusterIP 未分配；selector 键值与 Pod 标签不符；targetPort 具名端口拼错。
  - 区分点：对象在但后端空先看 selector（R1）；对象不在是创建阶段问题。
  - 查看命令/日志：Service 对象的 spec 与 status（`kubectl get svc <NAME> -o yaml`）。
  - 结论判据：spec.selector 与 Pod 标签对得上、targetPort 指向实际端口即可排除本环。
- **P2 EndpointSlice 控制器汇集后端**
  - 正常：每个 Service 对应一到多个 EndpointSlice，端点随 Pod 状态变化。
  - 异常：EndpointSlice 缺失或为空；端点 ready 全 false；带 skip-mirror 的 Endpoints 没被镜像。
  - 区分点：有 Pod 无端点看 selector 与标签；有端点但 ready=false 问题在 Pod 就绪不在 Service。
  - 查看命令/日志：带 kubernetes.io/service-name 标签的 EndpointSlice 的 endpoints 与 conditions。
  - 结论判据：端点地址与 Pod 一致且 ready=true 可排除本环。
- **P3 代理下发规则**
  - 正常：每节点都有对应转发规则，端点变化后随之更新。
  - 异常：EndpointSlice 正确但个别节点规则缺失或陈旧。
  - 区分点：全部节点不通指向前面环节；只有个别节点不通看该节点代理。
  - 查看命令/日志：服务代理日志与该节点规则，细节见 kube-proxy排查参考。
  - 结论判据：控制面正确而单节点异常即锁定数据面。
- **L1 访问虚拟 IP**
  - 正常：客户端到 ClusterIP:port 可达，名字能解析。
  - 异常：解析不到；解析到 Pod 地址而非虚拟 IP（headless）；端口写成 targetPort。
  - 区分点：解析失败看 k8s-dns排查参考；解析成功但连不上进后面环节。
  - 查看命令/日志：Service 的 clusterIP 与 ports；客户端解析结果。
  - 结论判据：解析到预期地址、端口为 port 而非 targetPort 可排除本环。
- **L2 转到后端 Pod**
  - 正常：请求落到 Ready 后端，targetPort 上有进程监听。
  - 异常：连接拒绝或超时；只有部分 Pod 收到流量；Local 策略下本机无端点被丢。
  - 区分点：地址对端口不通核对 R2；只有本机端点可用查 R6。
  - 查看命令/日志：EndpointSlice 端点与端口；Pod 实际监听端口。
  - 结论判据：端点地址、端口、进程监听三者一致可排除本环。
- **L3 外部流量入口**
  - 正常：外部地址能进入节点，LB 有外部地址。
  - 异常：外部拿不到客户端源 IP；Local 策略下无本机端点的节点不服务〔待复核〕。
  - 区分点：源 IP 丢失先看 externalTrafficPolicy 是否 Cluster。
  - 查看命令/日志：Service 的 externalTrafficPolicy 与 status 里的外部地址。
  - 结论判据：策略与源 IP 预期一致可排除本环。
- **L4 节点到后端**
  - 正常：进入节点后按集群内相同规则转发。
  - 异常：滚动更新期间流量中断；全部端点都在终止时行为与预期不符。
  - 区分点：代理通常忽略 terminating，但全部终止时可能继续转给同时 serving 的端点，是设计行为。
  - 查看命令/日志：EndpointSlice 端点的 serving 与 terminating。
  - 结论判据：端点条件变化与滚动更新时序吻合即为预期。

## 异常归因速查
| 现象 / 错误码 | 环节 | 归因类别（回指 R#） | 查看命令/日志 | 详细条目 |
|---|---|---|---|---|
| Service 存在但后端列表为空 | P2 | selector 与 Pod 标签不匹配（R1） | EndpointSlice 的 endpoints | |
| 端点有但 ready 为 false | P2 | Pod 未就绪（R4） | 端点 conditions；Pod 的 Ready | oss/k8s-pod.md |
| 地址对、连接被拒绝 | L2 | targetPort 与实际监听不符（R2） | Service 的 targetPort；Pod 容器端口 | |
| 滚动更新期间部分请求失败 | L4 | ready→terminating 切换窗口（R4） | 端点 serving 与 terminating 变化 | |
| 域名返回多个 Pod IP | L1 | headless 预期行为（R5） | Service 的 clusterIP 为 None | oss/k8s-dns.md |
| 外部访问拿不到客户端源 IP | L3 | 策略为 Cluster（R6）〔待复核〕 | externalTrafficPolicy | |
| 部分节点访问不通 | L3 L4 | Local 策略下无本机端点（R6） | 各节点本机端点分布 | oss/kube-proxy.md |

## 状态、事件与日志语义
| 来源 | 取值 | 含义 | 常见出现环节 |
|---|---|---|---|
| EndpointSlice 端点条件 | serving | 端点正在服务，应作为流量目标；对应 Pod Ready | P2 L4 |
| EndpointSlice 端点条件 | terminating | 端点在终止；Pod 收到删除时间戳时置位 | P2 L4 |
| EndpointSlice 端点条件 | ready | ≈ serving 且非 terminating；publishNotReadyAddresses 为 true 时恒 true | P2 |
| EndpointSlice 标签 | kubernetes.io/service-name | 标明所属 Service | P2 |
| Endpoints 标签 | endpointslice.kubernetes.io/skip-mirror | true 时不镜像成 EndpointSlice | P2 |

## 已验证组合（版本/环境特例数据）
- 本条链路版本无关，不绑定特定环境取值；上游依据 v1.32 至 v1.34 文档。
- 环境特例（如某集群 CIDR、某版本例外）不写进 oss，落到对应 personal 条目。

## 配置语义
| 配置项 | 默认 / 取值含义 | 改动后的行为后果 |
|---|---|---|
| spec.selector | 为空表示端点由外部进程管理 | 空 selector 且无人登记则没有端点 |
| ports[].targetPort | 数字或具名端口；不写等于 port | 具名端口按 Pod 容器端口名查找 |
| clusterIP | None 即 headless | headless 没有虚拟 IP，DNS 直接给 Pod 地址 |
| publishNotReadyAddresses | 默认 false；true 时 ready 恒 true | 未就绪 Pod 也被当作可用端点 |
| sessionAffinity | None 或 ClientIP，默认 None | ClientIP 让同一客户端落到同一后端 |
| internalTrafficPolicy | Local 只用本机端点，没有则丢 | 无本机端点节点上集群内访问失败 |
| externalTrafficPolicy | Local 保留源 IP、无第二跳 | 负载均衡需避开无本机端点的节点 |

## 边界与置信度说明
- **来源**：EndpointSlice 部分取自 kubernetes.io 官方概念页；Service 字段语义取自 API 字段说明，但经 OpenShift 与客户端库文档转载取得，升级版本时需回官方复核。
- **运行时取证**：kind 多节点集群下观测到 EndpointSlice 跨节点分布、Service DNS 解析与 HTTP 连通。
- **〔待复核〕项**：ClusterIP 由 apiserver 分配；EndpointSlice 控制器运行在 kube-controller-manager 内；Cluster 策略下源 IP 被改写；Local 策略下无本机端点节点不提供服务。
- **未覆盖**：每 EndpointSlice 端点数量上限与分片规则；拓扑感知路由；ExternalName；双栈 ipFamilies；多集群 Service。
- **版本差异**：v1.32 文档强调 terminating 端点 ready 恒 false，较新文档描述为「serving 且非 terminating」简写，结论一致。
