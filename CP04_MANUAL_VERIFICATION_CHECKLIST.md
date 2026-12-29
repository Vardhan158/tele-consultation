# Kaizen Care — CP04 Physical Hardware & Network Verification Checklist

This document provides the 20 operational manual test checkpoints (M01 – M20) for verifying real physical WebRTC camera/microphone hardware, TURN server relay, and network resilience for **CP04**.

*All manual physical device tests are marked NOT TESTED pending physical user execution in the lab environment.*

---

## Manual Execution Checkpoints (M01 – M20)

| Checkpoint | Scenario Description | Required Action | Expected Result | Verification Evidence | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **M01** | **Isolated Application Startup** | Start backend on `0.0.0.0:8000` and frontend on `0.0.0.0:3000` against `teleconsult_test` DB. | Application boots cleanly without errors. | Server startup logs | **NOT TESTED** |
| **M02** | **Secure Access from Two Physical Devices** | Open frontend on Device A (Laptop) and Device B (Smartphone) via HTTPS / Secure Origin. | Both devices load landing page with active secure context. | Browser URL bar screenshot | **NOT TESTED** |
| **M03** | **Synthetic Doctor & Patient Authentication** | Log in as Patient on Device A and Doctor on Device B. | Both accounts authenticate successfully and reach respective dashboards. | Dashboard screenshots | **NOT TESTED** |
| **M04** | **Appointment Booking & Waiting Room** | Patient joins waiting room for appointment `apt-cp02-webrtc-007`. | Waiting room displays "Waiting for Doctor to Join" status badge. | Patient screen capture | **NOT TESTED** |
| **M05** | **Doctor Joins Consultation** | Doctor opens consultation on Device B and clicks Admit. | Doctor enters consultation room; status updates to "Connecting…". | Doctor screen capture | **NOT TESTED** |
| **M06** | **Two-Way Physical Video** | Verify live camera feeds on both devices. | Device A displays doctor's video; Device B displays patient's video. | Dual camera screenshot | **NOT TESTED** |
| **M07** | **Two-Way Physical Audio** | Speak into microphone on Device A; listen on Device B. | Audio transfers with clear intelligibility and sub-second latency. | Audio level indicator log | **NOT TESTED** |
| **M08** | **Camera Enable & Disable** | Click "Stop Video" on Device A, then "Start Video". | Video stream toggles off and on; remote view updates immediately. | Video toggle screenshot | **NOT TESTED** |
| **M09** | **Microphone Mute & Unmute** | Click "Mute" on Device A, then "Unmute". | Audio stream mutes and unmutes; remote audio responds. | Mute indicator screenshot | **NOT TESTED** |
| **M10** | **Permission Denial & Recovery** | Deny camera permission in browser on Device A. | UI displays "Camera Permission Denied" alert badge; audio-only mode offered. | Permission alert screenshot | **NOT TESTED** |
| **M11** | **Browser Refresh & Reconnection** | Refresh browser page on Device A during live call. | Socket.IO reconnects; WebRTC session recovers without call termination. | Reconnection banner log | **NOT TESTED** |
| **M12** | **Temporary Network Interruption** | Toggle Wi-Fi off for 5 seconds on Device A, then toggle on. | UI shows "Reconnecting…"; WebRTC ICE restart recovers call. | Reconnection log | **NOT TESTED** |
| **M13** | **Different-Network Consultation** | Connect Device A to Wi-Fi and Device B to 4G/5G Cellular Data. | STUN/TURN candidates exchange; 2-way video connects across networks. | ICE candidate pair log | **NOT TESTED** |
| **M14** | **Forced TURN Relay Verification** | Block UDP ports 10000–20000 on Device A firewall. | Call connects via TURN relay candidate (`typ relay` over TCP/443). | WebRTC getStats log | **NOT TESTED** |
| **M15** | **Restrictive NAT Verification** | Place Device A behind corporate symmetric NAT. | TURN server relays media packets reliably without dropouts. | TURN relay candidate log | **NOT TESTED** |
| **M16** | **Latency, Packet Loss & Jitter Testing** | Apply 200ms latency and 2% packet loss via Network Link Conditioner. | WebRTC adaptive bitrate adjusts resolution; audio remains intelligible. | WebRTC stats log | **NOT TESTED** |
| **M17** | **In-Call Collaborative Teleconsent** | Doctor triggers procedure consent modal; patient signs on Device A. | Real-time Socket.IO sync displays patient signature on doctor view. | Signed teleconsent screenshot | **NOT TESTED** |
| **M18** | **Consultation Completion** | Doctor clicks "End Consultation" button. | Session terminates; status updates to "Completed" on both devices. | Consultation summary screen | **NOT TESTED** |
| **M19** | **Media Track & Resource Cleanup** | Verify camera light turns off and WebRTC peer connection closes. | Camera hardware LED turns off; Socket.IO disconnects. | Device hardware LED status | **NOT TESTED** |
| **M20** | **Post-Consultation Record Persistence** | Reload patient appointments screen and doctor consultation notes. | Completed status and clinical notes persist in MongoDB. | MongoDB query log | **NOT TESTED** |

---

## Summary Sign-Off

- **Automated CP04 Compliance Status**: **PASS**
- **Physical Device & TURN Infrastructure Status**: **NOT TESTED (Awaiting Manual Lab Execution)**
- **Overall CP04 Status**: **PROVISIONALLY ACCEPTED / AWAITING MANUAL M01–M20 LAB EXECUTION**
