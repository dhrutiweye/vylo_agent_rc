#!/usr/bin/env bash
# seed/kafka/create-topics.sh
# Pre-create the pipeline topics so consumers don't race broker auto-create.
# Broker is apache/kafka:3.8.1 (cp-kafka:7.6.0 is broken on arm64); CLIs live under /opt/kafka/bin/*.sh.
set -euo pipefail
TOPICS=(
  vylo_pipeline_audio_preprocess_input
  stt.job.status
  stt.job.submitted
  stt.job.submitted.dlq
  stt.diarization.completed
  stt.diarization.completed.dlq
  stt.elevenlabs.webhook_received
  stt.elevenlabs.webhook_received.dlq
  stt.live.job_ended
  stt.live.job_ended.dlq
  vylo_pipeline_transcript_input
  vylo_pipeline_tagging_output
  vylo_pipeline_ai_regenerate_input
  vylo_pipeline_ai_output
  vylo_pipeline_ai_error
)
for t in "${TOPICS[@]}"; do
  docker run --rm --network prreview-net apache/kafka:3.8.1 \
    /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 \
    --create --if-not-exists --topic "$t" --partitions 1 --replication-factor 1
done
docker run --rm --network prreview-net apache/kafka:3.8.1 \
  /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:9092 --list
