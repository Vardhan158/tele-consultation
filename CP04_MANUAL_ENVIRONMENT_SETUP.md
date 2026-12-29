# Kaizen Care — CP04 Manual Physical Environment Setup Guide

This document provides exact instructions for configuring an isolated local HTTPS / LAN environment to execute physical dual-device WebRTC camera/microphone testing for **CP04**.

---

## 1. Environment Architecture

```
+------------------------------------+          +------------------------------------+
| Device A: Patient Laptop / Desktop |          | Device B: Doctor Smartphone/Tablet |
| Browser: Chrome / Safari           |          | Browser: Safari / Chrome           |
| Role: Patient (patient@...)        |          | Role: Doctor (doctor@...)          |
+-----------------+------------------+          +-----------------+------------------+
                  |                                               |
                  |  HTTPS / WSS (Local LAN or mkcert SSL)         |
                  +-----------------------+-----------------------+
                                          |
                                          v
                    +-------------------------------------------+
                    | Local Test Server (Uvicorn + Vite)        |
                    | Host: 0.0.0.0                             |
                    | Backend API: Port 8000                    |
                    | Frontend App: Port 3000                   |
                    | Database: teleconsult_test (MongoDB Atlas)|
                    +-------------------------------------------+
```

---

## 2. Server Startup Commands

### Backend Server Startup
From `teleconsult/backend` directory:
```powershell
$env:RATE_LIMITING_ENABLED="false"
.venv\Scripts\python.exe -m uvicorn teleconsult.main:app --host 0.0.0.0 --port 8000
```

### Frontend Server Startup
From `teleconsult/frontend` directory:
```powershell
npx vite --host 0.0.0.0 --port 3000
```

---

## 3. Secure Context & LAN Access Configuration

### Secure Context Requirement for WebRTC Camera/Microphone Access
Modern browsers (Chrome, Safari, Edge) enforce strict Secure Context rules: `navigator.mediaDevices.getUserMedia()` is **blocked on plain HTTP non-localhost addresses** (e.g., `http://192.168.x.x:3000`).

To enable real physical camera and microphone access across two physical devices:

#### Option A: Local HTTPS with mkcert (Recommended)
1. Install `mkcert` (`choco install mkcert` or `brew install mkcert`).
2. Run `mkcert -install` and `mkcert localhost 127.0.0.1 <your-lan-ip>`.
3. Add `vite-plugin-mkcert` to `frontend/vite.config.js`.

#### Option B: Chrome Unsafely Treat Insecure Origin Flag (Quick Testing)
On the second physical device (Device B running Chrome):
1. Open `chrome://flags/#unsafely-treat-insecure-origin-as-secure`.
2. Enter `http://<your-lan-ip>:3000`.
3. Select **Enabled** and restart Chrome.

---

## 4. Test Accounts & Credentials

| Role | Email | Password | Workspace URL |
| :--- | :--- | :--- | :--- |
| **Patient** | `patient@teleconsult.local` | `PatientPassword123!` | `/dashboard` |
| **Doctor** | `doctor@teleconsult.local` | `DoctorPassword123!` | `/doctor/dashboard` |
| **Clinic Admin** | `clinic-admin@teleconsult.local` | `AdminPassword123!` | `/clinic/overview` |

---

## 5. Appointment Fixture Creation & Consultation Join Window

1. **Appointment ID**: `apt-cp02-webrtc-007`
2. **Join Window Requirement**: Consultations open 15 minutes before scheduled start time and remain accessible up to 30 minutes after scheduled start time.
3. **Automated Re-seeding API**:
   - `POST http://localhost:8000/admin/doctors/seed-pending-fixtures` (Seeds fresh pending doctors for Clinic Admin approval testing).

---

## 6. STUN & TURN Infrastructure Configuration

- **STUN Server**: `stun:stun.l.google.com:19302` (Configured in `backend/src/teleconsult/config/settings.py`).
- **TURN Relay Server**: Configurable in `settings.py` via `webrtc_turn_url`, `webrtc_turn_username`, `webrtc_turn_credential`.
- **CORS & Trusted Origins**: `backend/src/teleconsult/main.py` permits trusted localhost & LAN origins.
