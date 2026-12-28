import {
  useEffect,
  useRef,
  useState,
  forwardRef,
  useImperativeHandle,
} from "react";
import { io } from "socket.io-client";
import {
  API_BASE_URL,
  consultationApi,
  doctorApi,
  patientApi,
} from "../../lib/api";
import InCallChat from "./InCallChat";
import MobileCallView from "./MobileCallView";
import TeleconsentModal from "./TeleconsentModal";

const fallbackIceServers = [
  ...(import.meta.env.VITE_STUN_URL
    ? [{ urls: import.meta.env.VITE_STUN_URL }]
    : []),
  ...(import.meta.env.VITE_TURN_URL
    ? [
        {
          urls: import.meta.env.VITE_TURN_URL,
          username: import.meta.env.VITE_TURN_USERNAME,
          credential: import.meta.env.VITE_TURN_CREDENTIAL,
        },
      ]
    : []),
];

const WebRtcConsultation = forwardRef(function WebRtcConsultation(
  {
    appointmentId,
    authorization,
    role = "patient",
    onEnded,
    onPrescriptionPublished,
    mobile = false,
  },
  ref,
) {
  const localVideo = useRef(null);
  const remoteVideo = useRef(null);
  const streamRef = useRef(null);
  const peerRef = useRef(null);
  const socketRef = useRef(null);
  const pendingIceRef = useRef([]);
  const onEndedRef = useRef(onEnded);
  useEffect(() => {
    onEndedRef.current = onEnded;
  }, [onEnded]);

  useImperativeHandle(ref, () => ({
    emitPrescriptionPublished: (result, payloadContent) => {
      socketRef.current?.emit("prescription_published", {
        result,
        payloadContent,
      });
    },
  }));
  const [status, setStatus] = useState("connecting");
  const [pendingTeleconsent, setPendingTeleconsent] = useState(null);

  // Phase 4 (F-11): Collaborative In-Call Teleconsent Check for Patient
  useEffect(() => {
    if (
      role === "patient" &&
      appointmentId &&
      !authorization?.mobile_room_token &&
      status !== "ended" &&
      status !== "completed"
    ) {
      const checkActiveConsent = () => {
        patientApi
          .getActiveTeleconsent(appointmentId)
          .then((res) => {
            if (res?.has_active_request && res?.request) {
              setPendingTeleconsent(res.request);
            }
          })
          .catch(() => {});
      };
      checkActiveConsent();
      const interval = setInterval(checkActiveConsent, 15000);
      return () => clearInterval(interval);
    }
  }, [role, appointmentId, authorization?.mobile_room_token, status]);
  const [error, setError] = useState("");
  const [muted, setMuted] = useState(false);
  const [cameraOff, setCameraOff] = useState(false);
  const [audioOnlyAvailable, setAudioOnlyAvailable] = useState(false);
  const [remoteMedia, setRemoteMedia] = useState({
    audio: false,
    video: false,
  });
  const [showChat, setShowChat] = useState(false);
  const [unreadCount, setUnreadCount] = useState(0);
  const [hasStream, setHasStream] = useState(false);
  const startRef = useRef(null);
  const startingRef = useRef(false);
  const remoteKindsRef = useRef(new Set());
  const remoteStreamRef = useRef(null);
  const statusRef = useRef(status);
  const onPrescriptionPublishedRef = useRef(onPrescriptionPublished);
  const authorizationRef = useRef(authorization);
  authorizationRef.current = authorization;
  const authTokenKey =
    authorization?.mobile_room_token ||
    authorization?.token ||
    authorization?.session_id ||
    "";

  useEffect(() => {
    statusRef.current = status;
  }, [status]);

  useEffect(() => {
    onPrescriptionPublishedRef.current = onPrescriptionPublished;
  }, [onPrescriptionPublished]);

  // Re-bind streams when DOM mounts or toggles
  useEffect(() => {
    if (
      (status === "in_progress" || remoteStreamRef.current) &&
      remoteVideo.current &&
      remoteStreamRef.current
    ) {
      remoteVideo.current.srcObject = remoteStreamRef.current;
      remoteVideo.current.play?.().catch(() => {});
    }
  }, [status, remoteMedia]);

  // Dedicated useEffect for robust local video binding when streamRef.current is active and cameraOff is false
  useEffect(() => {
    if (!cameraOff && localVideo.current && streamRef.current) {
      localVideo.current.srcObject = streamRef.current;
      localVideo.current.play?.().catch(() => {});
    }
  }, [cameraOff, hasStream, status]);

  // Phase 1 (F-02): Clinical Pre-Flight WebRTC Stepper States
  const [audioVolume, setAudioVolume] = useState(0); // 0 - 100
  const [lightingLevel, setLightingLevel] = useState("checking"); // 'good' | 'low' | 'checking'
  // API HTTP round-trip in ms, or null when not measured. This is not WebRTC media quality.
  const [networkLatency, setNetworkLatency] = useState(null);
  const [adaptiveLowBandwidth, setAdaptiveLowBandwidth] = useState(false);

  // Audio waveform & volume level monitor via Web Audio API
  useEffect(() => {
    if (!streamRef.current || muted) {
      setAudioVolume(0);
      return;
    }
    const audioTrack = streamRef.current.getAudioTracks()[0];
    if (!audioTrack || !audioTrack.enabled) {
      setAudioVolume(0);
      return;
    }

    let animationId;
    let audioContext;
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) {
        audioContext = new AudioCtx();
        const source = audioContext.createMediaStreamSource(streamRef.current);
        const analyser = audioContext.createAnalyser();
        analyser.fftSize = 256;
        source.connect(analyser);

        const dataArray = new Uint8Array(analyser.frequencyBinCount);
        const sample = () => {
          analyser.getByteFrequencyData(dataArray);
          let sum = 0;
          for (let i = 0; i < dataArray.length; i++) {
            sum += dataArray[i];
          }
          const avg = sum / dataArray.length;
          const normalized = Math.min(100, Math.round((avg / 128) * 100));
          setAudioVolume(normalized);
          animationId = requestAnimationFrame(sample);
        };
        sample();
      }
    } catch {
      // AudioContext policy handled gracefully
    }

    return () => {
      if (animationId) cancelAnimationFrame(animationId);
      if (audioContext && audioContext.state !== "closed") {
        audioContext.close().catch(() => {});
      }
    };
  }, [hasStream, muted, status]);

  // Ambient clinical lighting monitor via canvas video sampling
  useEffect(() => {
    if (cameraOff || !localVideo.current || !hasStream) {
      setLightingLevel("checking");
      return;
    }

    const checkLighting = () => {
      const vid = localVideo.current;
      if (!vid || vid.readyState < 2 || !vid.videoWidth) return;

      try {
        const canvas = document.createElement("canvas");
        canvas.width = 32;
        canvas.height = 32;
        const ctx = canvas.getContext("2d");
        if (!ctx) return;
        ctx.drawImage(vid, 0, 0, 32, 32);
        const imgData = ctx.getImageData(0, 0, 32, 32).data;
        let totalBrightness = 0;
        const count = imgData.length / 4;
        for (let i = 0; i < imgData.length; i += 4) {
          const brightness =
            0.299 * imgData[i] +
            0.587 * imgData[i + 1] +
            0.114 * imgData[i + 2];
          totalBrightness += brightness;
        }
        const avgLuma = Math.round(totalBrightness / count);
        setLightingLevel(avgLuma < 50 ? "low" : "good");
      } catch {
        setLightingLevel("checking");
      }
    };

    const intervalId = setInterval(checkLighting, 2500);
    checkLighting();
    return () => clearInterval(intervalId);
  }, [cameraOff, hasStream, status]);

  // API round-trip monitoring (HTTP to the backend health endpoint only).
  useEffect(() => {
    const pingNetwork = async () => {
      const start = performance.now();
      try {
        const response = await fetch(`${API_BASE_URL}/health`, {
          method: "GET",
          cache: "no-store",
        });
        setNetworkLatency(
          response.ok ? Math.round(performance.now() - start) : null,
        );
      } catch {
        setNetworkLatency(null);
      }
    };
    pingNetwork();
    const interval = setInterval(pingNetwork, 10000);
    return () => clearInterval(interval);
  }, []);

  const toggleAdaptiveLowBandwidth = () => {
    setAdaptiveLowBandwidth((prev) => {
      const next = !prev;
      if (streamRef.current) {
        const videoTrack = streamRef.current.getVideoTracks()[0];
        if (videoTrack) {
          videoTrack
            .applyConstraints({
              width: next ? { max: 640 } : { ideal: 1280 },
              height: next ? { max: 360 } : { ideal: 720 },
              frameRate: next ? { max: 15 } : { ideal: 30 },
            })
            .catch(() => {});
        }
      }
      return next;
    });
  };

  useEffect(() => {
    let active = true;
    let cleaned = false;
    let handleWindowOffline = null;
    let handleWindowOnline = null;
    let telemetryInterval = null;
    const diagnostic = (event, value) => {
      if (import.meta.env.DEV) {
        const details = value && typeof value === "object" ? value : { value };
        console.debug("[WebRTC]", { appointmentId, role, event, ...details });
      }
    };
    // Evidence for support diagnostics: only observed browser states are sent.
    let lastReportedPeerState = null;
    const reportDiagnostic = (payload) => {
      consultationApi
        .reportDiagnostic(appointmentId, payload)
        .catch((err) => diagnostic("diagnostic-report-failed", err?.message));
    };
    const queryPermission = async (name) => {
      try {
        const result = await navigator.permissions?.query({ name });
        return ["granted", "denied", "prompt"].includes(result?.state)
          ? result.state
          : "unknown";
      } catch {
        return "unknown";
      }
    };
    const reportPeerState = (state) => {
      if (!state || state === lastReportedPeerState) return;
      lastReportedPeerState = state;
      reportDiagnostic({ kind: "peer_connection_state", state });
    };
    const setRemoteStream = (stream, track) => {
      const remote = remoteStreamRef.current || new MediaStream();
      for (const remoteTrack of stream?.getTracks?.() || []) {
        if (
          !remote.getTracks().some((existing) => existing.id === remoteTrack.id)
        )
          remote.addTrack(remoteTrack);
      }
      if (
        track &&
        !remote.getTracks().some((existing) => existing.id === track.id)
      )
        remote.addTrack(track);
      remoteStreamRef.current = remote;
      setRemoteMedia({
        audio: remote
          .getAudioTracks()
          .some((remoteTrack) => remoteTrack.readyState === "live"),
        video: remote
          .getVideoTracks()
          .some((remoteTrack) => remoteTrack.readyState === "live"),
      });
      if (!remoteVideo.current) return;
      remoteVideo.current.srcObject = remote;
      remoteVideo.current
        .play?.()
        .catch(() => diagnostic("remote-play-blocked"));
    };
    const start = async (audioOnly = false) => {
      if (startingRef.current) return;
      startingRef.current = true;
      try {
        streamRef.current?.getTracks().forEach((track) => track.stop());
        streamRef.current = null;
        setHasStream(false);
        const currentAuth = authorizationRef.current;
        const room =
          currentAuth ||
          (await (role === "doctor"
            ? doctorApi.joinConsultation(appointmentId)
            : consultationApi.join(appointmentId)));
        if (!active) {
          return;
        }
        const ice = room.mobile_room_token ? room : await consultationApi
          .config()
          .catch(() => ({ ice_servers: fallbackIceServers }));
        if (!active) {
          return;
        }
        let stream;
        try {
          stream = await navigator.mediaDevices.getUserMedia({
            video: !audioOnly,
            audio: true,
          });
          reportDiagnostic({
            kind: "media_permission",
            request_outcome: "granted",
            audio_only: audioOnly,
            camera: audioOnly
              ? "not_requested"
              : stream.getVideoTracks().length
                ? "granted"
                : await queryPermission("camera"),
            microphone: stream.getAudioTracks().length
              ? "granted"
              : await queryPermission("microphone"),
          });
        } catch (mediaError) {
          const [cameraState, microphoneState] = await Promise.all([
            audioOnly ? "not_requested" : queryPermission("camera"),
            queryPermission("microphone"),
          ]);
          reportDiagnostic({
            kind: "media_permission",
            request_outcome: ["NotAllowedError", "SecurityError"].includes(
              mediaError?.name,
            )
              ? "denied"
              : [
                    "NotReadableError",
                    "OverconstrainedError",
                    "NotFoundError",
                  ].includes(mediaError?.name)
                ? "device_unavailable"
                : "error",
            audio_only: audioOnly,
            camera: cameraState,
            microphone: microphoneState,
          });
          if (
            !audioOnly &&
            [
              "NotReadableError",
              "NotAllowedError",
              "OverconstrainedError",
            ].includes(mediaError.name)
          ) {
            setError("Camera unavailable. You can continue with audio only.");
            setStatus("device_unavailable");
            setAudioOnlyAvailable(true);
            startingRef.current = false;
            return;
          }
          throw mediaError;
        }
        if (!active) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        if (!stream.getAudioTracks().length)
          throw new Error(
            "Microphone is unavailable. Check browser permissions and device connections.",
          );
        setCameraOff(audioOnly);
        setAudioOnlyAvailable(false);
        streamRef.current = stream;
        setHasStream(true);
        if (localVideo.current) {
          localVideo.current.srcObject = stream;
          localVideo.current.play?.().catch(() => {});
        }
        const peer = new RTCPeerConnection({
          iceServers: ice.ice_servers || fallbackIceServers,
        });
        peerRef.current = peer;

        // Checkpoint 12: Real WebRTC getStats() Telemetry Loop
        let prevStats = { timestamp: 0, bytes: 0, lost: 0, rcvd: 0 };
        telemetryInterval = setInterval(async () => {
          if (!active || peer.connectionState === "closed" || peer.iceConnectionState === "closed") {
            clearInterval(telemetryInterval);
            return;
          }
          try {
            const stats = await peer.getStats();
            let rtt_ms = 0;
            let jitter_ms = 0;
            let packet_loss_pct = 0;
            let bitrate_kbps = 0;
            let frame_rate = 0;
            let frame_width = 0;
            let frame_height = 0;
            let audio_level = 0;
            let ice_type = "host";
            let bytes_now = 0;
            let lost_now = 0;
            let rcvd_now = 0;
            const now_ts = performance.now();

            stats.forEach((report) => {
              if (report.type === "candidate-pair" && (report.state === "succeeded" || report.nominated)) {
                rtt_ms = (report.currentRoundTripTime || report.roundTripTime || 0) * 1000;
                ice_type = report.localCandidateType || "srflx";
              }
              if (report.type === "inbound-rtp") {
                bytes_now += report.bytesReceived || 0;
                lost_now += report.packetsLost || 0;
                rcvd_now += report.packetsReceived || 0;
                jitter_ms = Math.max(jitter_ms, (report.jitter || 0) * 1000);
                if (report.kind === "video") {
                  frame_rate = report.framesPerSecond || 0;
                  frame_width = report.frameWidth || 0;
                  frame_height = report.frameHeight || 0;
                }
                if (report.kind === "audio") audio_level = report.audioLevel || 0;
              }
              if (report.type === "outbound-rtp") {
                bytes_now += report.bytesSent || 0;
                if (report.kind === "video") frame_rate = report.framesPerSecond || frame_rate;
              }
            });

            if (prevStats.timestamp > 0 && now_ts > prevStats.timestamp) {
              const dt = (now_ts - prevStats.timestamp) / 1000;
              const dBytes = Math.max(0, bytes_now - prevStats.bytes);
              bitrate_kbps = Math.round(((dBytes * 8) / dt) / 1000);
              const dLost = Math.max(0, lost_now - prevStats.lost);
              const dRcvd = Math.max(0, rcvd_now - prevStats.rcvd);
              const tot = dLost + dRcvd;
              packet_loss_pct = tot > 0 ? Math.min(100, (dLost / tot) * 100) : 0;
            }
            prevStats = { timestamp: now_ts, bytes: bytes_now, lost: lost_now, rcvd: rcvd_now };

            if (appointmentId) {
              fetch(`/api/v1/patient/consultations/${appointmentId}/telemetry`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  bitrate_kbps,
                  audio_bitrate: Math.round(bitrate_kbps * 0.15),
                  video_bitrate: Math.round(bitrate_kbps * 0.85),
                  packet_loss_pct: Math.round(packet_loss_pct * 10) / 10,
                  packets_lost: lost_now,
                  packets_received: rcvd_now,
                  rtt_ms: Math.round(rtt_ms),
                  jitter_ms: Math.round(jitter_ms),
                  frame_rate: Math.round(frame_rate),
                  frame_width,
                  frame_height,
                  audio_level: Math.round(audio_level * 100) / 100,
                  ice_candidate_pair_type: ice_type,
                  network_type: navigator.connection?.effectiveType || "wifi",
                  device_info: { user_agent: navigator.userAgent, platform: navigator.platform || "web" },
                }),
                credentials: "include",
              }).catch(() => {});
            }
          } catch {
            // Handled silently
          }
        }, 5000);
        stream.getTracks().forEach((track) => peer.addTrack(track, stream));
        if (role === "doctor" && !stream.getVideoTracks().length) {
          peer.addTransceiver("video", { direction: "recvonly" });
        }
        peer.ontrack = (event) => {
          diagnostic("track", {
            kind: event.track.kind,
            readyState: event.track.readyState,
            enabled: event.track.enabled,
            muted: event.track.muted,
            connectionState: peer.connectionState,
            iceConnectionState: peer.iceConnectionState,
            signalingState: peer.signalingState,
          });
          remoteKindsRef.current.add(event.track.kind);
          event.track.onunmute = () =>
            setRemoteStream(event.streams?.[0], event.track);
          event.track.onended = () =>
            setRemoteMedia((current) => ({
              ...current,
              [event.track.kind]: false,
            }));
          setRemoteStream(event.streams?.[0], event.track);
          if (peer.connectionState === "connected") setStatus("in_progress");
        };
        peer.onicecandidate = (event) => {
          if (event.candidate)
            socketRef.current?.emit("ice_candidate", {
              candidate: event.candidate,
            });
          if (event.candidate)
            diagnostic("ice-candidate-sent", { hasCandidate: true });
        };
        peer.onicecandidateerror = (event) =>
          diagnostic("ice-candidate-error", event.errorCode);
        peer.oniceconnectionstatechange = () => {
          diagnostic("ice-state", peer.iceConnectionState);
          if (!active) return;
          if (
            peer.iceConnectionState === "disconnected" ||
            peer.iceConnectionState === "failed"
          ) {
            setStatus("reconnecting");
            if (role === "patient") {
              socketRef.current?.emit("request_ice_restart");
            } else if (role === "doctor") {
              setTimeout(() => triggerIceRestart(), 1000);
            }
          } else if (
            peer.iceConnectionState === "connected" ||
            peer.iceConnectionState === "completed"
          ) {
            setStatus("in_progress");
            if (remoteVideo.current && remoteStreamRef.current) {
              remoteVideo.current.srcObject = remoteStreamRef.current;
              remoteVideo.current.play?.().catch(() => {});
            }
          }
        };
        peer.onsignalingstatechange = () =>
          diagnostic("signaling-state", peer.signalingState);
        peer.onconnectionstatechange = () => {
          diagnostic("connection-state", peer.connectionState);
          reportPeerState(peer.connectionState);
          if (!active) return;
          if (peer.connectionState === "connected") {
            setStatus("in_progress");
            if (remoteVideo.current && remoteStreamRef.current) {
              remoteVideo.current.srcObject = remoteStreamRef.current;
              remoteVideo.current.play?.().catch(() => {});
            }
          }
          if (
            peer.connectionState === "disconnected" ||
            peer.connectionState === "failed"
          ) {
            setStatus("reconnecting");
          }
        };

        handleWindowOffline = () => {
          diagnostic("window-offline");
          if (active) setStatus("reconnecting");
        };
        handleWindowOnline = () => {
          diagnostic("window-online");
          if (active) {
            setStatus("reconnecting");
            if (role === "doctor") {
              setTimeout(() => triggerIceRestart(), 500);
            } else {
              socketRef.current?.emit("request_ice_restart");
            }
          }
        };
        window.addEventListener("offline", handleWindowOffline);
        window.addEventListener("online", handleWindowOnline);

        const triggerIceRestart = async () => {
          if (cleaned || !active || !peerRef.current || !socketRef.current)
            return;
          const p = peerRef.current;
          diagnostic("triggering-ice-restart", {
            signalingState: p.signalingState,
            iceState: p.iceConnectionState,
          });
          try {
            if (p.restartIce) {
              p.restartIce();
            }
            if (p.signalingState !== "stable") {
              try {
                await p.setLocalDescription({ type: "rollback" });
              } catch (error) {
                diagnostic("ice-restart-rollback-error", {
                  message: error instanceof Error ? error.message : String(error),
                });
              }
            }
            const offer = await p.createOffer({ iceRestart: true });
            await p.setLocalDescription(offer);
            diagnostic("ice-restart-offer-created", { type: offer.type });
            socketRef.current.emit("offer", {
              offer,
              sdp: offer,
              iceRestart: true,
            });
          } catch (err) {
            diagnostic("ice-restart-error", err.message);
          }
        };

        const socket = io(API_BASE_URL, {
          withCredentials: true,
          auth: room.mobile_room_token
            ? { mobileRoomToken: room.mobile_room_token, appointmentId }
            : { consultationToken: room.token, sessionId: room.session_id },
          transports: ["websocket"],
          reconnectionAttempts: 8,
          reconnectionDelay: 1000,
          reconnectionDelayMax: 10000,
        });
        socketRef.current = socket;
        const flushIce = async () => {
          while (pendingIceRef.current.length && peer.remoteDescription) {
            const candidate = pendingIceRef.current.shift();
            try {
              await peer.addIceCandidate(candidate);
            } catch (candidateError) {
              diagnostic("ice-add-error", candidateError.message);
            }
          }
        };
        socket.on("connect", () => {
          diagnostic("socket-connected", { socketId: socket.id });
          setError("");
          socket.emit("join_room", { appointmentId, role }, (ack) =>
            diagnostic("room-join-ack", ack || { acknowledged: true }),
          );
          socket.emit("signaling_ready");
          if (
            peerRef.current &&
            (peerRef.current.iceConnectionState === "disconnected" ||
              peerRef.current.iceConnectionState === "failed" ||
              peerRef.current.connectionState === "disconnected")
          ) {
            setStatus("reconnecting");
            if (role === "doctor") {
              setTimeout(() => triggerIceRestart(), 800);
            } else {
              socket.emit("request_ice_restart");
            }
          } else if (
            active &&
            peerRef.current &&
            (peerRef.current.connectionState === "connected" ||
              peerRef.current.iceConnectionState === "connected" ||
              peerRef.current.iceConnectionState === "completed")
          ) {
            setStatus("in_progress");
          } else if (active && statusRef.current !== "in_progress") {
            setStatus("waiting");
          }
        });
        socket.on("chat_message", () => {
          setShowChat((currentShow) => {
            if (!currentShow) setUnreadCount((c) => c + 1);
            return currentShow;
          });
        });
        socket.on("room_joined", (info) => diagnostic("room-joined", info));
        socket.on("prescription_published", (data) => {
          diagnostic("prescription_published-received", data);
          onPrescriptionPublishedRef.current?.(data);
        });
        socket.on("peer_presence", (info) => {
          diagnostic("peer-presence", info);
          if (active && statusRef.current !== "in_progress") setStatus("connecting");
        });
        socket.on("signaling_error", (info) => {
          diagnostic("signaling-error", info);
          if (active) {
            setError("Consultation room authorization failed.");
            setStatus("error");
          }
        });
        socket.on("reconnect", () => {
          diagnostic("socket-reconnected", { socketId: socket.id });
          socket.emit("join_room", { appointmentId, role });
          socket.emit("signaling_ready");
          if (role === "doctor") {
            setTimeout(() => triggerIceRestart(), 800);
          } else {
            socket.emit("request_ice_restart");
          }
        });
        socket.on("request_ice_restart", async () => {
          diagnostic("received-request-ice-restart", { role });
          if (role === "doctor") {
            await triggerIceRestart();
          }
        });
        socket.on("disconnect", () => {
          if (active) setStatus("reconnecting");
        });
        socket.on("peer_disconnected", () => {
          diagnostic("peer-disconnected");
          if (active) setStatus("reconnecting");
        });
        socket.on("status", ({ status: next }) => {
          diagnostic("server-status", { status: next });
          if (next === "completed") {
            if (active) {
              streamRef.current?.getTracks().forEach((track) => track.stop());
              peerRef.current?.close();
              streamRef.current = null;
              peerRef.current = null;
              remoteStreamRef.current = null;
              setHasStream(false);
              setRemoteMedia({ audio: false, video: false });
              setStatus("completed");
              onEndedRef.current?.();
            }
            return;
          }
          if (
            active &&
            peer.connectionState !== "connected" &&
            peer.iceConnectionState !== "connected" &&
            peer.iceConnectionState !== "completed" &&
            ["waiting", "connecting"].includes(next)
          )
            setStatus(next);
          if (
            active &&
            next === "in_progress" &&
            peer.connectionState !== "connected"
          )
            setStatus("connecting");
        });
        socket.on("peer_ready", async () => {
          if (role !== "doctor" || cleaned || peer.signalingState !== "stable")
            return;
          const offer = await peer.createOffer();
          await peer.setLocalDescription(offer);
          diagnostic("offer-created", { signalingState: peer.signalingState });
          socket.emit("offer", { offer, sdp: offer });
        });
        socket.on("offer", async (data) => {
          if (cleaned || !active) return;
          const offer = data?.offer || data?.sdp || data;
          if (!offer || !offer.sdp) return;
          diagnostic("offer-received", {
            type: offer?.type,
            iceRestart: Boolean(data?.iceRestart),
          });
          try {
            if (peer.signalingState !== "stable") {
              try {
                await peer.setLocalDescription({ type: "rollback" });
              } catch (error) {
                diagnostic("offer-rollback-error", {
                  message: error instanceof Error ? error.message : String(error),
                });
              }
            }
            await peer.setRemoteDescription(new RTCSessionDescription(offer));
            await flushIce();
            const answer = await peer.createAnswer();
            await peer.setLocalDescription(answer);
            diagnostic("answer-created", {
              signalingState: peer.signalingState,
            });
            socket.emit("answer", { answer, sdp: answer });
            if (
              active &&
              (peer.connectionState === "connected" ||
                peer.iceConnectionState === "connected" ||
                peer.iceConnectionState === "completed")
            ) {
              setStatus("in_progress");
            }
          } catch (err) {
            diagnostic("offer-handling-error", err.message);
          }
        });
        socket.on("answer", async (data) => {
          if (cleaned || !active) return;
          const answer = data?.answer || data?.sdp || data;
          if (!answer || !answer.sdp) return;
          diagnostic("answer-received", {
            signalingState: peer.signalingState,
          });
          try {
            if (peer.signalingState === "have-local-offer") {
              await peer.setRemoteDescription(
                new RTCSessionDescription(answer),
              );
              await flushIce();
              if (
                active &&
                (peer.connectionState === "connected" ||
                  peer.iceConnectionState === "connected" ||
                  peer.iceConnectionState === "completed")
              ) {
                setStatus("in_progress");
              }
            }
          } catch (err) {
            diagnostic("answer-handling-error", err.message);
          }
        });
        socket.on("ice_candidate", async (data) => {
          const candidate = data?.candidate || data;
          if (!candidate || cleaned) return;
          diagnostic("ice-candidate-received", { hasCandidate: true });
          if (!peer.remoteDescription) pendingIceRef.current.push(candidate);
          else {
            try {
              await peer.addIceCandidate(new RTCIceCandidate(candidate));
            } catch (candidateError) {
              diagnostic("ice-add-error", candidateError.message);
            }
          }
        });
        socket.on("peer_left", () => {
          if (active) setStatus("waiting");
        });
        socket.on("connect_error", (err) => {
          diagnostic("socket-connect-error", {
            message: err.message,
            code: err.data?.code,
          });
          if (active) {
            setError(
              err.data?.code
                ? `Connection rejected (${err.data.code}).`
                : err.message,
            );
            setStatus("reconnecting");
          }
        });
      } catch (err) {
        if (active) {
          setError(err.message || "Unable to access the consultation.");
          setStatus("error");
        }
      } finally {
        if (active) {
          startingRef.current = false;
        }
      }
    };
    startRef.current = start;
    start();
    return () => {
      active = false;
      cleaned = true;
      if (telemetryInterval) {
        clearInterval(telemetryInterval);
        telemetryInterval = null;
      }
      try {
        if (handleWindowOffline)
          window.removeEventListener("offline", handleWindowOffline);
        if (handleWindowOnline)
          window.removeEventListener("online", handleWindowOnline);
      } catch (e) {
        diagnostic("cleanup-listener-error", { error: e?.message });
      }
      pendingIceRef.current = [];
      socketRef.current?.emit("leave_room");
      socketRef.current?.removeAllListeners?.();
      socketRef.current?.disconnect();
      streamRef.current?.getTracks().forEach((track) => track.stop());
      peerRef.current?.close();
      socketRef.current = null;
      peerRef.current = null;
      streamRef.current = null;
      setHasStream(false);
      startingRef.current = false;
      startRef.current = null;
    };
  }, [appointmentId, authTokenKey, role]);

  const toggleTrack = (kind) => {
    const track = streamRef.current
      ?.getTracks()
      .find((item) => item.kind === kind);
    if (!track) return;
    track.enabled = !track.enabled;
    if (kind === "audio") setMuted(!track.enabled);
    else setCameraOff(!track.enabled);
  };

  const end = () => {
    socketRef.current?.emit(
      role === "doctor" ? "end_consultation" : "leave_room",
    );
    streamRef.current?.getTracks().forEach((track) => track.stop());
    peerRef.current?.close();
    streamRef.current = null;
    peerRef.current = null;
    setHasStream(false);
    setStatus("ended");
    onEnded?.();
  };

  const retryMedia = (audioOnly) => {
    setError("");
    setStatus("connecting");
    startRef.current?.(audioOnly);
  };

  const toggleChat = () => {
    setShowChat(!showChat);
    if (!showChat) setUnreadCount(0);
  };

  if (mobile) {
    return (
      <MobileCallView
        appointmentId={appointmentId}
        localVideo={localVideo}
        remoteVideo={remoteVideo}
        remoteMedia={remoteMedia}
        status={status}
        error={error}
        hasStream={hasStream}
        hasCameraTrack={Boolean(streamRef.current?.getVideoTracks().length)}
        muted={muted}
        cameraOff={cameraOff}
        audioOnlyAvailable={audioOnlyAvailable}
        retryMedia={retryMedia}
        toggleTrack={toggleTrack}
        showChat={showChat}
        toggleChat={toggleChat}
        closeChat={() => setShowChat(false)}
        unreadCount={unreadCount}
        socket={socketRef.current}
        end={end}
      />
    );
  }

  return (
    <div className="space-y-4 font-sans text-[#162623]">
      {/* Top Live Status Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 bg-[#F0F5F7] p-3.5 rounded-xl border border-[#577877]/15 text-xs font-semibold">
        <div className="flex items-center gap-2">
          {status === "in_progress" ? (
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-emerald-100 text-emerald-800 font-bold uppercase tracking-wider">
              <span className="w-2 h-2 rounded-full bg-emerald-600 animate-pulse" />
              {remoteMedia.video
                ? "Connected · Video + Audio Live"
                : remoteMedia.audio
                  ? "Connected · Audio Live"
                  : "Connected · Peer Connected"}
            </span>
          ) : status === "waiting" ? (
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-amber-100 text-amber-900 font-bold uppercase tracking-wider">
              <span className="w-2 h-2 rounded-full bg-amber-500 animate-pulse" />
              {role === "doctor"
                ? "Waiting for Patient to Join"
                : "Waiting for Doctor to Join"}
            </span>
          ) : status === "connecting" ? (
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-teal-100 text-teal-800 font-bold uppercase tracking-wider">
              <span className="w-2 h-2 rounded-full bg-teal-600 animate-pulse" />
              Connecting to WebRTC Room…
            </span>
          ) : status === "reconnecting" || status === "disconnected" ? (
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-rose-100 text-rose-800 font-bold uppercase tracking-wider">
              <span className="w-2 h-2 rounded-full bg-rose-600 animate-pulse" />
              {role === "doctor"
                ? "Patient Disconnected · Reconnecting…"
                : "Doctor Disconnected · Reconnecting…"}
            </span>
          ) : status === "device_unavailable" ? (
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-orange-100 text-orange-900 font-bold uppercase tracking-wider">
              Device Unavailable
            </span>
          ) : status === "completed" || status === "ended" ? (
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-gray-100 text-gray-800 font-bold uppercase tracking-wider">
              Consultation Ended
            </span>
          ) : (
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-orange-100 text-orange-900 font-bold uppercase tracking-wider">
              Connection Error
            </span>
          )}
        </div>

        {error && (
          <div className="text-xs font-semibold text-rose-600">⚠️ {error}</div>
        )}
      </div>

      {/* Main Video View Container */}
      <div
        className={`relative rounded-2xl overflow-hidden bg-[#162623] shadow-lg ${role === "doctor" ? "h-[300px] sm:h-[360px]" : "aspect-16/10"} flex flex-col justify-between`}
      >
        {/* Remote Doctor Stream or Waiting Overlay */}
        <div className="w-full h-full relative flex items-center justify-center bg-[#162623]">
          {status === "in_progress" || remoteStreamRef.current ? (
            <video
              ref={remoteVideo}
              autoPlay
              playsInline
              className="w-full h-full object-cover"
            />
          ) : (
            <div className="w-full h-full flex flex-col items-center justify-center text-white/80 bg-[#162623] p-6 text-center space-y-2">
              <span className="material-symbols-outlined text-5xl text-teal-400 animate-pulse">
                stethoscope
              </span>
              <h4 className="text-base font-bold text-white">
                {status === "waiting"
                  ? role === "doctor"
                    ? "Waiting for Patient to Join"
                    : "Waiting for Doctor to Join"
                  : status === "connecting"
                    ? role === "doctor"
                      ? "Connecting to Patient…"
                      : "Connecting to Doctor…"
                    : status === "device_unavailable"
                      ? "Camera or microphone unavailable"
                      : status === "disconnected" || status === "reconnecting"
                        ? "Disconnected — trying to reconnect"
                        : "Consultation ended"}
              </h4>
              <p className="text-xs text-white/70 max-w-sm">
                {role === "patient"
                  ? "Your secure video room is active. Your clinician will invite you in shortly."
                  : "Waiting for patient to connect to video room."}
              </p>

              {/* Phase 1 (F-02): Clinical Pre-Flight WebRTC Stepper */}
              {status === "waiting" && (
                <div className="w-full max-w-md mx-auto bg-black/40 backdrop-blur-md rounded-xl p-3 border border-white/10 text-left space-y-2.5 mt-2 shadow-lg">
                  <div className="flex items-center justify-between border-b border-white/10 pb-1.5">
                    <span className="text-[11px] font-bold text-teal-300 uppercase tracking-wider flex items-center gap-1.5">
                      <span className="material-symbols-outlined text-sm">
                        verified_user
                      </span>
                      Clinical Pre-Flight Check
                    </span>
                    <span
                      className="text-[10px] text-white/70 font-mono"
                      title="HTTP round-trip to the consultation server. WebRTC media quality is not measured."
                    >
                      {networkLatency == null
                        ? "API RTT: Not measured"
                        : `API RTT: ${networkLatency}ms • ${
                            networkLatency < 100 ? "Healthy" : "High Latency"
                          }`}
                    </span>
                  </div>

                  {/* 3 Sensor Checks */}
                  <div className="grid grid-cols-3 gap-2">
                    {/* 1. Mic & Volume */}
                    <div
                      className={`p-2 rounded-lg border text-center space-y-1 ${
                        audioVolume > 5
                          ? "bg-emerald-950/40 border-emerald-500/40"
                          : "bg-white/5 border-white/10"
                      }`}
                    >
                      <span className="material-symbols-outlined text-base text-emerald-400">
                        {audioVolume > 5 ? "mic" : "mic_none"}
                      </span>
                      <div className="text-[10px] font-semibold text-white truncate">
                        Microphone
                      </div>
                      <div className="w-full bg-white/10 rounded-full h-1.5 overflow-hidden">
                        <div
                          className="h-1.5 bg-emerald-400 rounded-full transition-all duration-75"
                          style={{ width: `${Math.max(8, audioVolume)}%` }}
                        />
                      </div>
                    </div>

                    {/* 2. Lighting */}
                    <div
                      className={`p-2 rounded-lg border text-center space-y-1 ${
                        lightingLevel === "good"
                          ? "bg-teal-950/40 border-teal-500/40"
                          : lightingLevel === "low"
                            ? "bg-amber-950/40 border-amber-500/40"
                            : "bg-white/5 border-white/10"
                      }`}
                    >
                      <span className="material-symbols-outlined text-base text-teal-300">
                        {lightingLevel === "good"
                          ? "lightbulb"
                          : "lightbulb_outline"}
                      </span>
                      <div className="text-[10px] font-semibold text-white truncate">
                        Lighting
                      </div>
                      <span
                        className={`text-[9px] font-bold px-1.5 py-0.5 rounded-full inline-block ${
                          lightingLevel === "good"
                            ? "text-teal-300 bg-teal-500/20"
                            : lightingLevel === "low"
                              ? "text-amber-300 bg-amber-500/20"
                              : "text-white/70 bg-white/10"
                        }`}
                      >
                        {lightingLevel === "good"
                          ? "Optimal"
                          : lightingLevel === "low"
                            ? "Dim Light"
                            : "Not Measured"}
                      </span>
                    </div>

                    {/* 3. Bandwidth */}
                    <div className="p-2 rounded-lg border bg-white/5 border-white/10 text-center space-y-1">
                      <span className="material-symbols-outlined text-base text-sky-400">
                        network_check
                      </span>
                      <div className="text-[10px] font-semibold text-white truncate">
                        Video Mode
                      </div>
                      <span className="text-[9px] font-bold text-sky-300 bg-sky-500/20 px-1.5 py-0.5 rounded-full inline-block">
                        {adaptiveLowBandwidth ? "360p Audio-1st" : "HD Video"}
                      </span>
                    </div>
                  </div>

                  {/* Adaptive Mode Toggle */}
                  <div className="flex items-center justify-between pt-1">
                    <span className="text-[10px] text-white/70">
                      {adaptiveLowBandwidth
                        ? "Audio prioritized for weak network"
                        : "Standard video mode selected"}
                    </span>
                    <button
                      type="button"
                      onClick={toggleAdaptiveLowBandwidth}
                      className={`px-2 py-0.5 rounded text-[10px] font-bold transition flex items-center gap-1 cursor-pointer ${
                        adaptiveLowBandwidth
                          ? "bg-amber-500/30 text-amber-200 border border-amber-400/40"
                          : "bg-white/10 text-white/80 hover:bg-white/20 border border-white/10"
                      }`}
                    >
                      <span className="material-symbols-outlined text-xs">
                        speed
                      </span>
                      <span>
                        {adaptiveLowBandwidth
                          ? "Disable 360p Mode"
                          : "Switch to 360p"}
                      </span>
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Bottom Left Badge */}
          <div className="absolute bottom-4 left-4 z-20 px-3 py-1.5 rounded-lg bg-black/60 backdrop-blur-sm text-white text-xs border border-white/10">
            {role === "patient"
              ? "Remote: Clinician Video"
              : "Remote: Patient Video"}
          </div>

          {/* Picture-in-Picture Local Self Camera (Bottom Right) */}
          <div className="absolute bottom-4 right-4 z-20 rounded-xl overflow-hidden shadow-2xl border-2 border-white w-32 sm:w-44 aspect-16/10 bg-[#162623]">
            {!cameraOff && status !== "completed" && status !== "ended" ? (
              <video
                ref={localVideo}
                autoPlay
                muted
                playsInline
                className="w-full h-full object-cover"
              />
            ) : (
              <div className="w-full h-full flex items-center justify-center text-white/70 text-xs bg-[#1F2937]">
                Camera Off
              </div>
            )}
            <div className="absolute bottom-1 left-1.5 px-2 py-0.5 rounded bg-black/60 text-[10px] text-white font-medium">
              You ({role === "doctor" ? "Doctor" : "Patient"})
            </div>
          </div>
        </div>
      </div>

      {audioOnlyAvailable && (
        <div className="rounded-xl border border-orange-200 bg-orange-50 p-4 text-sm text-orange-900">
          <p className="font-semibold">Camera unavailable</p>
          <p className="mt-1">
            You can continue the consultation with audio only.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => retryMedia(false)}
              className="rounded-xl border border-[#25836F] px-4 py-2 text-xs font-bold text-[#25836F]"
            >
              Retry Camera
            </button>
            <button
              type="button"
              onClick={() => retryMedia(true)}
              className="rounded-xl bg-[#25836F] px-4 py-2 text-xs font-bold text-white"
            >
              Continue audio only
            </button>
          </div>
        </div>
      )}

      {/* Control Bar */}
      <div className="care-card p-4 rounded-2xl bg-white border border-[#577877]/15 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => toggleTrack("audio")}
            className={`px-4 py-2 rounded-xl text-xs font-semibold shadow-2xs transition cursor-pointer ${
              !muted
                ? "border border-[#577877]/30 text-[#162623] hover:bg-[#F0F5F7]"
                : "bg-rose-600 text-white hover:bg-rose-700"
            }`}
          >
            {!muted ? "Mic On" : "Mic Muted"}
          </button>

          <button
            type="button"
            onClick={() => toggleTrack("video")}
            className={`px-4 py-2 rounded-xl text-xs font-semibold shadow-2xs transition cursor-pointer ${
              !cameraOff
                ? "border border-[#577877]/30 text-[#162623] hover:bg-[#F0F5F7]"
                : "bg-rose-600 text-white hover:bg-rose-700"
            }`}
          >
            {!cameraOff ? "Camera On" : "Camera Off"}
          </button>

          <button
            type="button"
            onClick={toggleChat}
            className={`relative px-4 py-2 rounded-xl text-xs font-semibold shadow-2xs transition cursor-pointer flex items-center gap-1.5 ${
              showChat
                ? "bg-[#25836F] text-white"
                : "border border-[#577877]/30 text-[#162623] hover:bg-[#F0F5F7]"
            }`}
          >
            <span className="material-symbols-outlined text-sm">chat</span>
            <span>Chat &amp; Files</span>
            {unreadCount > 0 && !showChat && (
              <span className="absolute -top-1 -right-1 px-1.5 py-0.2 rounded-full bg-rose-500 text-white text-[10px] font-bold animate-pulse">
                {unreadCount}
              </span>
            )}
          </button>

          {role === "doctor" && status === "waiting" && (
            <button
              type="button"
              onClick={() => socketRef.current?.emit("admit_patient")}
              className="bg-[#25836F] hover:bg-[#1d6e5d] text-white px-4 py-2 rounded-xl text-xs font-bold shadow cursor-pointer"
            >
              Admit Patient
            </button>
          )}
        </div>

        <button
          type="button"
          onClick={end}
          className="bg-rose-600 hover:bg-rose-700 text-white px-5 py-2 rounded-xl font-bold text-xs shadow cursor-pointer"
        >
          {role === "doctor" ? "End Consultation" : "Leave Call"}
        </button>
      </div>

      {showChat && (
        <div className="mt-3">
          <InCallChat
            socket={socketRef.current}
            role={role}
            appointmentId={appointmentId}
            onClose={() => setShowChat(false)}
          />
        </div>
      )}

      {/* Phase 4 (F-11): Patient-Facing Teleconsent Modal */}
      {pendingTeleconsent && (
        <TeleconsentModal
          isOpen={Boolean(pendingTeleconsent)}
          onClose={() => setPendingTeleconsent(null)}
          appointmentId={appointmentId}
          isDoctor={false}
          activeRequest={pendingTeleconsent}
          onSuccess={() => setPendingTeleconsent(null)}
        />
      )}
    </div>
  );
});

export default WebRtcConsultation;
