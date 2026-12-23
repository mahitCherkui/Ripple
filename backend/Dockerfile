# Read-only Ripple API (JDK only, no dependencies). Build: docker build -f backend/Dockerfile .
FROM eclipse-temurin:21-jdk AS build
WORKDIR /src
COPY backend/src src
RUN javac -Xlint:all -Werror --release 11 -d out src/ripple/*.java

FROM eclipse-temurin:21-jre
RUN useradd --create-home --uid 10001 ripple
COPY --from=build /src/out /app
USER ripple
# inside a container the port must be reachable from outside; everywhere else the API is local only
ENV RIPPLE_BIND=0.0.0.0
EXPOSE 8080
# no curl/wget needed: bash's /dev/tcp sends the request
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s CMD bash -c \
  'exec 3<>/dev/tcp/127.0.0.1/8080 && printf "GET /v1/health HTTP/1.0\r\n\r\n" >&3 && head -1 <&3 | grep -q " 200 "'
ENTRYPOINT ["java", "-XX:MaxRAMPercentage=75", "-cp", "/app", "ripple.ApiServer", "/data/export/v1", "8080"]
