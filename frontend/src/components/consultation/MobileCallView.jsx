import InCallChat from "./InCallChat";

const callStatus = {
  in_progress: "Connected",
  waiting: "Waiting for your clinician",
  connecting: "Connecting…",
  reconnecting: "Reconnecting…",
  disconnected: "Reconnecting…",
  device_unavailable: "Camera or microphone unavailable",
  completed: "Consultation ended",
  ended: "Consultation ended",
};

function CallControl({ icon, label, actionLabel, onClick, active, disabled, danger, badge }) {
  return (
    <button
      type="button"
      aria-label={actionLabel}
      aria-pressed={active}
      onClick={onClick}
      disabled={disabled}
      className="relative flex min-w-0 flex-col items-center gap-1.5 rounded-xl text-xs font-medium text-white focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-teal-200 disabled:opacity-45"
    >
      <span className={`grid size-12 place-items-center rounded-full border transition-colors ${
        danger ? "border-red-400/30 bg-[#C83248]" : active
          ? "border-teal-100/45 bg-teal-100 text-[#123532]"
          : "border-white/20 bg-[#222D3C]"
      }`}>
        <span aria-hidden="true" className="material-symbols-outlined text-[23px]">{icon}</span>
      </span>
      <span>{label}</span>
      {badge > 0 && (
        <span aria-hidden="true" className="absolute top-0 right-2 rounded-full bg-[#25836F] px-1.5 py-0.5 text-[10px]">
          {badge}
        </span>
      )}
    </button>
  );
}

export default function MobileCallView({
  appointmentId, localVideo, remoteVideo, remoteMedia, status, error,
  hasStream, hasCameraTrack, muted, cameraOff, audioOnlyAvailable, retryMedia, toggleTrack,
  showChat, toggleChat, closeChat, unreadCount, socket, end,
}) {
  const statusLabel = callStatus[status] || "Connection error";
  const connected = status === "in_progress";

  return (
    <section aria-label="Video consultation" className="relative isolate flex h-dvh min-h-0 flex-col overflow-hidden bg-[#101923] text-white">
      <video ref={remoteVideo} autoPlay playsInline aria-label="Clinician video"
        className={`absolute inset-0 size-full object-cover ${remoteMedia.video ? "" : "opacity-0"}`} />

      <div className="absolute inset-x-0 top-0 z-10 bg-linear-to-b from-[#101923]/95 to-transparent px-4 pt-4 pb-12">
        <div role="status" className="inline-flex max-w-full items-center gap-2 rounded-full border border-white/15 bg-[#101923]/85 px-3 py-1.5 text-xs font-medium text-white">
          <span className={`size-2 shrink-0 rounded-full ${connected ? "bg-[#76E5C3]" : "bg-amber-300"}`} />
          {statusLabel}
        </div>
      </div>

      <div className="relative flex min-h-0 flex-1 flex-col items-center justify-center px-5 py-12">
        {!remoteMedia.video && (
          <div className="flex flex-col items-center gap-3 text-center">
            <span aria-hidden="true" className="material-symbols-outlined grid size-16 place-items-center rounded-full bg-teal-200/10 text-3xl text-[#A9E7DA]">stethoscope</span>
            {connected && <p className="text-sm font-semibold">Clinician camera off</p>}
          </div>
        )}
        {error && <p role="alert" className="mt-3 max-w-sm rounded-xl bg-[#101923]/95 px-3 py-2 text-center text-sm text-white">{error}</p>}
        {audioOnlyAvailable && (
          <div className="mt-3 flex flex-wrap justify-center gap-2">
            <button type="button" onClick={() => retryMedia(false)} className="rounded-lg border border-white/35 bg-[#101923] px-3 py-2.5 text-xs font-semibold">Retry camera</button>
            <button type="button" onClick={() => retryMedia(true)} className="rounded-lg bg-[#A9E7DA] px-3 py-2.5 text-xs font-semibold text-[#123532]">Continue with audio</button>
          </div>
        )}
      </div>

      {hasStream && (
        <div className="pointer-events-none absolute right-4 bottom-26 z-10 h-[min(24dvh,9rem)] min-h-14 w-[clamp(4.5rem,26vw,7rem)] overflow-hidden rounded-2xl border border-white/35 bg-[#222D3C] shadow-xl">
          <video ref={localVideo} autoPlay muted playsInline aria-label="Your video preview"
            className={`size-full scale-x-[-1] object-cover ${cameraOff ? "opacity-0" : ""}`} />
          {cameraOff && <span aria-hidden="true" className="material-symbols-outlined absolute inset-0 grid place-items-center text-xl text-white/75">videocam_off</span>}
          <span className="absolute bottom-1.5 left-1.5 rounded-md bg-[#101923]/90 px-1.5 py-0.5 text-[11px]">You</span>
        </div>
      )}

      <div className="relative z-10 bg-linear-to-t from-[#101923] via-[#101923]/95 to-[#101923]/75 px-2 pt-3 pb-3">
        <div role="group" aria-label="Call controls" className="mx-auto grid max-w-sm grid-cols-4 gap-1">
          <CallControl icon={muted ? "mic_off" : "mic"} label="Mic" actionLabel={muted ? "Unmute microphone" : "Mute microphone"} onClick={() => toggleTrack("audio")} active={muted} disabled={!hasStream} />
          <CallControl icon={cameraOff ? "videocam_off" : "videocam"} label="Camera" actionLabel={cameraOff ? "Turn camera on" : "Turn camera off"} onClick={() => toggleTrack("video")} active={cameraOff} disabled={!hasCameraTrack} />
          <CallControl icon="chat_bubble" label="Chat" actionLabel="Chat and files" onClick={toggleChat} active={showChat} badge={unreadCount} />
          <CallControl icon="call_end" label="Leave" actionLabel="Leave call" onClick={end} danger />
        </div>
      </div>

      {showChat && (
        <div className="absolute inset-x-2 bottom-24 z-20 mx-auto max-h-[min(72dvh,38rem)] max-w-lg overflow-y-auto rounded-2xl shadow-2xl">
          <InCallChat socket={socket} role="patient" appointmentId={appointmentId} onClose={closeChat} />
        </div>
      )}
    </section>
  );
}
