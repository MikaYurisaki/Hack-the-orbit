import os
import sys
import socket

if __name__ == "__main__":
    Host = os.getenv("HOST", "localhost")
    Port = int(os.getenv("PORT", 31337))

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.connect((Host, Port))
    fsock = sock.makefile('rw')

    ticket = os.getenv("TICKET", "")
    if len(ticket):
        print(fsock.readline().strip())
        fsock.write(ticket + '\n')
        fsock.flush()
        print("Sent Ticket: ", ticket)

    plan = """
    2026-11-23T00:00:00Z sun_point
    2026-11-23T00:00:00Z sun_point
    2026-11-23T08:05:00Z imaging
    2026-11-23T08:10:00Z sun_point
    2026-11-23T09:42:00Z imaging
    2026-11-23T09:46:00Z sun_point
    2026-11-23T18:38:00Z data_downlink
    2026-11-23T18:42:00Z sun_point
    2026-11-23T20:15:00Z data_downlink
    2026-11-23T20:16:00Z sun_point
    2026-11-24T00:28:00Z wheel_desaturate
    2026-11-24T00:34:00Z sun_point
    2026-11-24T00:38:00Z wheel_desaturate
    2026-11-24T00:39:00Z sun_point
    2026-11-24T00:44:00Z wheel_desaturate
    2026-11-24T00:45:00Z sun_point
    2026-11-24T00:46:00Z wheel_desaturate
    2026-11-24T00:47:00Z sun_point
    2026-11-24T00:50:00Z wheel_desaturate
    2026-11-24T00:51:00Z sun_point
    2026-11-24T00:57:00Z wheel_desaturate
    2026-11-24T00:58:00Z sun_point
    2026-11-24T02:01:00Z wheel_desaturate
    2026-11-24T02:06:00Z sun_point
    2026-11-24T02:11:00Z wheel_desaturate
    2026-11-24T02:12:00Z sun_point
    2026-11-24T02:27:00Z wheel_desaturate
    2026-11-24T02:28:00Z sun_point
    2026-11-24T02:35:00Z wheel_desaturate
    2026-11-24T02:36:00Z sun_point
    2026-11-24T03:34:00Z wheel_desaturate
    2026-11-24T03:38:00Z sun_point
    2026-11-24T03:44:00Z wheel_desaturate
    2026-11-24T03:45:00Z sun_point
    2026-11-24T03:54:00Z wheel_desaturate
    2026-11-24T03:55:00Z sun_point
    2026-11-24T04:08:00Z wheel_desaturate
    2026-11-24T04:09:00Z sun_point
    2026-11-24T05:07:00Z wheel_desaturate
    2026-11-24T05:12:00Z sun_point
    2026-11-24T05:35:00Z wheel_desaturate
    2026-11-24T05:36:00Z sun_point
    2026-11-24T06:40:00Z wheel_desaturate
    2026-11-24T06:46:00Z sun_point
    2026-11-24T06:56:00Z wheel_desaturate
    2026-11-24T06:57:00Z sun_point
    2026-11-24T07:11:00Z wheel_desaturate
    2026-11-24T07:12:00Z sun_point
    2026-11-24T07:13:00Z wheel_desaturate
    2026-11-24T07:14:00Z sun_point
    2026-11-24T07:17:00Z imaging
    2026-11-24T07:22:00Z sun_point
    2026-11-24T08:22:00Z wheel_desaturate
    2026-11-24T08:32:00Z sun_point
    2026-11-24T08:36:00Z wheel_desaturate
    2026-11-24T08:37:00Z sun_point
    2026-11-24T08:53:00Z imaging
    2026-11-24T08:57:00Z sun_point
    2026-11-24T10:02:00Z wheel_desaturate
    2026-11-24T10:13:00Z sun_point
    2026-11-24T11:18:00Z wheel_desaturate
    2026-11-24T11:24:00Z sun_point
    2026-11-24T11:26:00Z wheel_desaturate
    2026-11-24T11:27:00Z sun_point
    2026-11-24T11:39:00Z wheel_desaturate
    2026-11-24T11:40:00Z sun_point
    2026-11-24T11:41:00Z wheel_desaturate
    2026-11-24T11:42:00Z sun_point
    2026-11-24T11:50:00Z wheel_desaturate
    2026-11-24T11:51:00Z sun_point
    2026-11-24T12:51:00Z wheel_desaturate
    2026-11-24T12:57:00Z sun_point
    2026-11-24T12:58:00Z wheel_desaturate
    2026-11-24T12:59:00Z sun_point
    2026-11-24T13:13:00Z wheel_desaturate
    2026-11-24T13:14:00Z sun_point
    2026-11-24T13:26:00Z wheel_desaturate
    2026-11-24T13:27:00Z sun_point
    2026-11-24T14:24:00Z wheel_desaturate
    2026-11-24T14:28:00Z sun_point
    2026-11-24T14:30:00Z wheel_desaturate
    2026-11-24T14:31:00Z sun_point
    2026-11-24T14:39:00Z wheel_desaturate
    2026-11-24T14:40:00Z sun_point
    2026-11-24T14:52:00Z wheel_desaturate
    2026-11-24T14:53:00Z sun_point
    2026-11-24T15:57:00Z wheel_desaturate
    2026-11-24T16:05:00Z sun_point
    2026-11-24T16:15:00Z wheel_desaturate
    2026-11-24T16:16:00Z sun_point
    2026-11-24T17:30:00Z wheel_desaturate
    2026-11-24T17:35:00Z sun_point
    2026-11-24T17:40:00Z wheel_desaturate
    2026-11-24T17:41:00Z sun_point
    2026-11-24T17:50:00Z data_downlink
    2026-11-24T17:54:00Z sun_point
    2026-11-24T19:05:00Z wheel_desaturate
    2026-11-24T19:14:00Z sun_point
    2026-11-24T19:17:00Z wheel_desaturate
    2026-11-24T19:18:00Z sun_point
    2026-11-24T19:26:00Z data_downlink
    2026-11-24T19:27:00Z sun_point
    2026-11-24T19:36:00Z wheel_desaturate
    2026-11-24T19:37:00Z sun_point
    2026-11-24T20:36:00Z wheel_desaturate
    2026-11-24T20:44:00Z sun_point
    2026-11-24T20:53:00Z wheel_desaturate
    2026-11-24T20:54:00Z sun_point
    2026-11-24T22:09:00Z wheel_desaturate
    2026-11-24T22:16:00Z sun_point
    2026-11-24T22:33:00Z wheel_desaturate
    2026-11-24T22:35:00Z sun_point
    2026-11-24T22:40:00Z wheel_desaturate
    2026-11-24T22:41:00Z sun_point
    2026-11-24T23:41:00Z wheel_desaturate
    2026-11-24T23:46:00Z sun_point
    2026-11-24T23:49:00Z wheel_desaturate
    2026-11-24T23:50:00Z sun_point
    2026-11-24T23:57:00Z wheel_desaturate
    2026-11-24T23:58:00Z sun_point
    run
"""
    for line in plan:
        fsock.write(line)
    fsock.flush()
    while True:
        line = fsock.readline()
        if len(line) == 0:
            break
        print(line.strip())
        sys.stdout.flush()

        if "flag" in line:
            break
        if "Mission Failed" in line:
            break
