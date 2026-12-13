---
name: p2a-stock-note
description: >-
  收到有初始数量和已发数量的中文交接请求时，把库存变化整理成一条可复核的交接记录。
metadata:
  version: "1"
---

读取同目录的 [交接格式](references/format.md)。用用户提供的初始数量减去已发数量，核对余量，保留原单位。按格式写一行；信息不够时先询问缺失项。
