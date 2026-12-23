=== LaunchLink (rfmagic) — 附件说明 ===

包内文件：
  firmware.bin   -----> 载荷固件 ROM（题目目标；没有 flag，flag 在服务端运行时注入模拟器的 Flag Device）
  vmips          -----> 定制 vmips MIPS 模拟器（x86_64 Linux 可执行文件，已映射 Flag Device 到物理地址 0x02008000）
  README_player.txt --> 本文件

远端服务：
  nc 119.45.187.186 17217
  连上后第一行发: TEAM <你的 token>
  之后你就是在通过 UART 直接和运行中的固件对话（服务端启动 vmips 时会把本队的 FLAG 放进 Flag Device）。

本地调试（Linux / WSL）：
  chmod +x vmips
  ./vmips -o memsize=2097152 firmware.bin
  # 本地不设 FLAG 时 Flag Device 里是 "empty"，但协议行为与远端一致，方便逆向和试 payload
  FLAG=SATCTF{local} ./vmips -o memsize=2097152 firmware.bin   # 可选：本地放一个假 flag 验证利用是否成功

提示：
  - 固件是一个 2400bps/调制解调链路风格的 MAC 层：先做安全参数协商（更新 block size、nonce 交换、共享密钥、MD5 派生会话密钥），
    然后用加密的 DCH 消息收发。
  - 逆向固件里的 PDU 分片重组逻辑，注意重组长度按 LF 位所在分片的序号计算——乱序发送分片可以造成堆溢出。
  - 溢出后可以伪造分片覆盖返回地址/寄存器，调用固件自己的 IO 写函数，把 0x02008000（Flag Device）的内容发回 UART。
  - 可参考的方向：MIPS 小端（-EL, r3000），固件里已有现成的 WriteData 调用点与 g_iodata 全局指针。
