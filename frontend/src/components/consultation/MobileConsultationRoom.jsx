import { useEffect, useState } from "react";
import WebRtcConsultation from "./WebRtcConsultation";

export default function MobileConsultationRoom() {
  const [room, setRoom] = useState(null);
  const [timedOut, setTimedOut] = useState(false);

  useEffect(() => {
    const receiveRoom = ({ detail }) => {
      if (detail?.appointmentId && detail.authorization?.mobile_room_token) {
        setRoom(detail);
      }
    };
    window.addEventListener("kaizen:consultation", receiveRoom);
    window.ReactNativeWebView?.postMessage("consultation-ready");
    const timeout = window.setTimeout(() => setTimedOut(true), 15000);
    return () => {
      window.removeEventListener("kaizen:consultation", receiveRoom);
      window.clearTimeout(timeout);
    };
  }, []);

  return (
    <main className="min-h-dvh bg-[#101923]">
      {room ? (
        <WebRtcConsultation
          mobile
          appointmentId={room.appointmentId}
          authorization={room.authorization}
          onEnded={() => window.ReactNativeWebView?.postMessage("consultation-ended")}
        />
      ) : (
        <p role="status" className="grid min-h-dvh place-items-center px-6 text-center text-sm text-white">
          {timedOut || !window.ReactNativeWebView
            ? "Open the video room from your visit in the Kaizen Care app."
            : "Connecting to your consultation…"}
        </p>
      )}
    </main>
  );
}
