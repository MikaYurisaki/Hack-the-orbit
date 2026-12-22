# Hack-a-Sat 2020 Qualifier · Track the Sat (antenna) · 官方题容器兼容版
# 原版 challenge-Dockerfile 用 python:3.7-slim + python-dev，
# 在新版 Debian 源上 python-dev 已废弃，构建失败；这里改用 python:3.9-slim
# 并锁定 2020 年主流的 skyfield/attrs 版本，题面逻辑与官方源码完全一致。
FROM python:3.9-slim

WORKDIR /challenge
RUN pip install --no-cache-dir "skyfield==1.16" "attrs==20.3.0"

COPY challenge.py hacksat_servokit.py hacksat_servo.py solution_file.py \
     antenna_control.py orbit.py randomize_challenge.py \
     active.txt worldcities_agg.csv /challenge/

CMD ["python", "-u", "/challenge/challenge.py", \
     "--tle-file", "/challenge/active.txt", \
     "--groundstation-file", "/challenge/worldcities_agg.csv"]
