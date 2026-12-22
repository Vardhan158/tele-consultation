import React, { useEffect, useState, useCallback, useRef } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  SafeAreaView,
  ActivityIndicator,
  AppState,
  Modal,
  PermissionsAndroid,
  Platform,
  StyleSheet,
  Linking,
  ScrollView,
} from 'react-native';
import { WebView } from 'react-native-webview';
import { SafeAreaView as InsetSafeAreaView } from 'react-native-safe-area-context';
import {
  Camera,
  PhoneOff,
  ShieldCheck,
  Clock,
  AlertCircle,
  CheckCircle2,
  RefreshCw,
  ArrowLeft,
} from 'lucide-react-native';
import { apiClient } from '../../../api/client';

const MOBILE_ROOM_URL = 'https://tele-consultation-1.onrender.com/mobile-consultation';
const MOBILE_ROOM_ORIGIN = 'https://tele-consultation-1.onrender.com';

export default function VideoConsultationScreen({ route, navigation }: any) {
  const { appointmentId } = route.params || {};
  const [phase, setPhase] = useState<'preflight' | 'waiting' | 'call' | 'ended'>('preflight');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Permission state
  const [permissionStatus, setPermissionStatus] = useState<'checking' | 'granted' | 'denied' | 'permanently_denied'>('checking');

  // Teleconsent state
  const [teleconsentActive, setTeleconsentActive] = useState(false);
  const [signed, setSigned] = useState(false);

  // Consultation session join data & status
  const [joinData, setJoinData] = useState<any>(null);
  const [consultationStatus, setConsultationStatus] = useState<string>('waiting');

  // In-call control states
  const [roomAuthorization, setRoomAuthorization] = useState<{
    mobile_room_token: string;
    ice_servers: Array<{ urls: string; username?: string; credential?: string }>;
  } | null>(null);
  const [callPageReady, setCallPageReady] = useState(false);
  const webViewRef = useRef<WebView<unknown>>(null);
  const [endCallModalVisible, setEndCallModalVisible] = useState(false);

  const preflightRunning = useRef(false);

  const checkPermissionsAndNetwork = useCallback(async (requestMissing: boolean) => {
    if (!appointmentId || preflightRunning.current) return;
    preflightRunning.current = true;

    try {
      setLoading(true);
      setError(null);
      setPermissionStatus('checking');

      if (Platform.OS === 'android') {
        const permissions = [
          PermissionsAndroid.PERMISSIONS.CAMERA,
          PermissionsAndroid.PERMISSIONS.RECORD_AUDIO,
        ];
        const granted = await Promise.all(
          permissions.map(permission => PermissionsAndroid.check(permission)),
        );
        const missing = permissions.filter((_, index) => !granted[index]);

        if (missing.length > 0) {
          const results = requestMissing ? await PermissionsAndroid.requestMultiple(missing) : null;
          if (missing.some(permission => results?.[permission] !== PermissionsAndroid.RESULTS.GRANTED)) {
            const permanentlyDenied = missing.some(
              permission => results?.[permission] === PermissionsAndroid.RESULTS.NEVER_ASK_AGAIN,
            );
            setPermissionStatus(permanentlyDenied ? 'permanently_denied' : 'denied');
            return;
          }
        }
      }
      setPermissionStatus('granted');

      // Network readiness check via health ping
      await apiClient.get('/health');

      // Check teleconsent
      try {
        const consentRes = await apiClient.get(`/patient/consultations/${appointmentId}/teleconsent/active`);
        if (consentRes.data) {
          setTeleconsentActive(true);
          setSigned(consentRes.data.signed || false);
        }
      } catch {
        setTeleconsentActive(false);
      }

      // Call join endpoint to enforce payment verification, ownership, and joining window
      const joinRes = await apiClient.post(`/patient/consultations/${appointmentId}/join`);
      setJoinData(joinRes.data);
      setConsultationStatus(joinRes.data.status || 'waiting');
      setPhase('waiting');
    } catch (err: any) {
      setError(err?.message || 'Unable to join consultation room. Please check payment status and joining window.');
    } finally {
      preflightRunning.current = false;
      setLoading(false);
    }
  }, [appointmentId]);

  useEffect(() => {
    checkPermissionsAndNetwork(true);
  }, [checkPermissionsAndNetwork]);

  useEffect(() => {
    if (Platform.OS !== 'android' || phase !== 'preflight' ||
        (permissionStatus !== 'denied' && permissionStatus !== 'permanently_denied')) {
      return;
    }

    const subscription = AppState.addEventListener('change', state => {
      if (state === 'active') checkPermissionsAndNetwork(false);
    });
    return () => subscription.remove();
  }, [checkPermissionsAndNetwork, permissionStatus, phase]);

  // 2. Poll consultation status in waiting room
  useEffect(() => {
    if (phase === 'waiting' && joinData?.session_id) {
      let active = true;
      let authorizing = false;
      const interval = setInterval(async () => {
        if (authorizing) return;
        authorizing = true;
        try {
          const res = await apiClient.get(`/patient/consultations/${appointmentId}/status`);
          if (!active) return;
          if (res.data?.status) {
            setConsultationStatus(res.data.status);
            if (res.data.status === 'in_progress') {
              const room = await apiClient.post(`/patient/consultations/${appointmentId}/mobile-room`).catch((err: Error) => {
                if (active) setError(err.message);
                return null;
              });
              if (!active) return;
              clearInterval(interval);
              if (room) {
                setRoomAuthorization(room.data);
                setPhase('call');
              }
            } else if (res.data.status === 'completed') {
              setPhase('ended');
              clearInterval(interval);
            }
          }
        } catch {
          // Ignore transient poll errors
        } finally {
          authorizing = false;
        }
      }, 4000);
      return () => {
        active = false;
        clearInterval(interval);
      };
    }
  }, [phase, joinData, appointmentId]);

  useEffect(() => {
    if (phase !== 'call' || callPageReady || error) return;
    const timeout = setTimeout(() => setError('The video room did not load. Return to Visits to try again.'), 15000);
    return () => clearTimeout(timeout);
  }, [phase, callPageReady, error]);

  const handleSignTeleconsent = async () => {
    try {
      await apiClient.post(`/patient/consultations/${appointmentId}/teleconsent/sign`, {
        signature: 'Patient Digital Signature',
      });
      setSigned(true);
    } catch (err: any) {
      setError(err.message || 'Unable to sign teleconsent.');
    }
  };

  const handleEndCall = async () => {
    try {
      if (joinData?.session_id) {
        await apiClient.post(`/patient/consultations/${appointmentId}/disconnected`);
      }
    } catch {
      // Ignore
    }
    setEndCallModalVisible(false);
    setPhase('ended');
    navigation.goBack();
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <ActivityIndicator size="large" color="#295255" />
        <Text style={styles.loadingText}>Initializing secure consultation room...</Text>
      </SafeAreaView>
    );
  }

  // User-friendly permission screen when permissions are denied or permanently denied
  if (permissionStatus === 'denied' || permissionStatus === 'permanently_denied') {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <View style={styles.permissionCard}>
          <View style={styles.permissionIconBox}>
            <Camera color="#D92D20" size={36} />
          </View>
          <Text style={styles.errorTitle}>Camera & Mic Access Needed</Text>
          <Text style={styles.errorText}>
            Kaizen Care requires camera and microphone permissions to conduct secure video consultations with your doctor.
          </Text>

          <TouchableOpacity style={styles.primaryActionButton} onPress={() => Linking.openSettings()}>
            <RefreshCw color="#FFFFFF" size={16} style={{ marginRight: 8 }} />
            <Text style={styles.primaryActionText}>Open App Settings</Text>
          </TouchableOpacity>

          <TouchableOpacity style={styles.settingsButton} onPress={() => checkPermissionsAndNetwork(false)}>
            <Text style={styles.settingsButtonText}>Check Permissions Again</Text>
          </TouchableOpacity>

          <TouchableOpacity style={styles.leaveButton} onPress={() => navigation.goBack()}>
            <Text style={styles.leaveButtonText}>Return to Visits</Text>
          </TouchableOpacity>
        </View>
      </SafeAreaView>
    );
  }

  if (error) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <AlertCircle color="#D92D20" size={48} />
        <Text style={styles.errorTitle}>Consultation Access Restricted</Text>
        <Text style={styles.errorText}>{error}</Text>
        <TouchableOpacity style={styles.retryButton} onPress={() => navigation.goBack()}>
          <ArrowLeft color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
          <Text style={styles.retryButtonText}>Return to Visits</Text>
        </TouchableOpacity>
      </SafeAreaView>
    );
  }

  // --- Phase 1: Waiting Room ---
  if (phase === 'waiting') {
    return (
      <SafeAreaView style={styles.screen}>
        {/* Header */}
        <View style={styles.headerRow}>
          <TouchableOpacity style={styles.backButton} onPress={() => navigation.goBack()}>
            <ArrowLeft color="#162623" size={22} />
          </TouchableOpacity>
          <Text style={styles.headerTitle}>Waiting Room</Text>
          <View style={{ width: 40 }} />
        </View>

        <ScrollView contentContainerStyle={styles.scrollContent} showsVerticalScrollIndicator={false}>
          {/* Status Banner */}
          <View style={styles.waitingCard}>
            <View style={styles.waitingIconBox}>
              <Clock color="#295255" size={32} />
            </View>
            <Text style={styles.waitingTitle}>Waiting for Specialist</Text>
            <Text style={styles.waitingSubtitle}>
              You are securely checked into the waiting room. The attending doctor will admit you shortly.
            </Text>
            <View style={styles.statusPill}>
              <View style={styles.greenDot} />
              <Text style={styles.statusPillText}>Status: {consultationStatus.toUpperCase()}</Text>
            </View>
          </View>

          {/* Teleconsent requirement */}
          {teleconsentActive && !signed && (
            <View style={styles.card}>
              <Text style={styles.cardSectionTitle}>Teleconsultation Consent</Text>
              <Text style={styles.consentText}>
                Please review and sign the digital teleconsultation consent form to participate in the video session.
              </Text>
              <TouchableOpacity style={styles.consentButton} onPress={handleSignTeleconsent}>
                <ShieldCheck color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
                <Text style={styles.consentButtonText}>Sign Teleconsent</Text>
              </TouchableOpacity>
            </View>
          )}

          {/* Network & Device Readiness */}
          <View style={styles.card}>
            <Text style={styles.cardSectionTitle}>Device & Network Readiness</Text>
            <View style={styles.checkRow}>
              <CheckCircle2 color="#0F766E" size={18} style={{ marginRight: 8 }} />
              <Text style={styles.checkText}>Camera & Microphone Permissions Granted</Text>
            </View>
            <View style={styles.checkRow}>
              <CheckCircle2 color="#0F766E" size={18} style={{ marginRight: 8 }} />
              <Text style={styles.checkText}>Encrypted Signaling Connection Ready</Text>
            </View>
            <View style={[styles.checkRow, { borderBottomWidth: 0 }]}>
              <CheckCircle2 color="#0F766E" size={18} style={{ marginRight: 8 }} />
              <Text style={styles.checkText}>Payment & Joining Window Verified</Text>
            </View>
          </View>

          {/* Quick Action to Force Check or Leave */}
          <View style={{ marginTop: 12, gap: 12 }}>
            <TouchableOpacity
              style={styles.primaryActionButton}
              onPress={() => checkPermissionsAndNetwork(true)}
            >
              <RefreshCw color="#FFFFFF" size={16} style={{ marginRight: 8 }} />
              <Text style={styles.primaryActionText}>Refresh Status</Text>
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.leaveButton}
              onPress={() => navigation.goBack()}
            >
              <Text style={styles.leaveButtonText}>Leave Waiting Room</Text>
            </TouchableOpacity>
          </View>
        </ScrollView>
      </SafeAreaView>
    );
  }

  // --- Phase 2: Secure Video Call Room (Integrated via WebView with WebRTC & Socket.IO) ---
  return (
    <InsetSafeAreaView style={styles.callScreen}>
      {/* Top Header with Back Button */}
      <View style={styles.callHeader}>
        <TouchableOpacity style={styles.callHeaderBackBtn} onPress={() => setEndCallModalVisible(true)}>
          <ArrowLeft color="#FFFFFF" size={20} />
        </TouchableOpacity>
        <Text style={styles.callHeaderTitle}>Consultation Room</Text>
        <View style={{ width: 40 }} />
      </View>

      <WebView<unknown>
        ref={webViewRef}
        source={{ uri: MOBILE_ROOM_URL }}
        onShouldStartLoadWithRequest={request => request.url === MOBILE_ROOM_URL}
        style={{ flex: 1, backgroundColor: '#0F172A', opacity: callPageReady ? 1 : 0 }}
        javaScriptEnabled={true}
        sharedCookiesEnabled={false}
        thirdPartyCookiesEnabled={false}
        mediaPlaybackRequiresUserAction={false}
        allowsInlineMediaPlayback={true}
        onMessage={({ nativeEvent }) => {
          // Android can report the sender's origin rather than the full document URL.
          if (nativeEvent.url !== MOBILE_ROOM_URL && nativeEvent.url !== MOBILE_ROOM_ORIGIN) return;
          if (nativeEvent.data === 'consultation-ready' && roomAuthorization) {
            setCallPageReady(true);
            const detail = JSON.stringify({ appointmentId, authorization: roomAuthorization });
            webViewRef.current?.injectJavaScript(`
              if (window.location.href === ${JSON.stringify(MOBILE_ROOM_URL)}) {
                window.dispatchEvent(new CustomEvent('kaizen:consultation', { detail: ${detail} }));
              }
              true;
            `);
          } else if (nativeEvent.data === 'consultation-ended') {
            handleEndCall();
          }
        }}
        onHttpError={() => setError('The video room could not load. Return to Visits to try again.')}
        onError={() => setError('WebRTC video connection error occurred.')}
      />

      {/* End Call Confirmation Modal */}
      <Modal visible={endCallModalVisible} transparent animationType="fade">
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <View style={styles.errorIconBox}>
              <PhoneOff color="#D92D20" size={40} />
            </View>
            <Text style={styles.modalTitle}>End Consultation?</Text>
            <Text style={styles.modalSubtitle}>
              Are you sure you want to leave or end this secure video consultation?
            </Text>

            <TouchableOpacity
              style={[styles.primaryModalButton, { backgroundColor: '#D92D20' }]}
              onPress={handleEndCall}
            >
              <Text style={styles.primaryModalButtonText}>End Call</Text>
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.secondaryModalButton}
              onPress={() => setEndCallModalVisible(false)}
            >
              <Text style={styles.secondaryModalButtonText}>Return to Room</Text>
            </TouchableOpacity>
          </View>
        </View>
      </Modal>
    </InsetSafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: '#F0F5F7' },
  callScreen: { flex: 1, backgroundColor: '#0F172A' },
  centerContainer: { flex: 1, justifyContent: 'center', alignItems: 'center', backgroundColor: '#F0F5F7', padding: 20 },
  loadingText: { fontFamily: 'Poppins-Medium', fontSize: 14, color: '#577877', marginTop: 12 },
  errorTitle: { fontFamily: 'Poppins-Bold', fontSize: 18, color: '#162623', marginTop: 12 },
  errorText: { fontFamily: 'Poppins-Regular', fontSize: 13, color: '#577877', textAlign: 'center', marginVertical: 8 },
  retryButton: { flexDirection: 'row', alignItems: 'center', backgroundColor: '#295255', paddingHorizontal: 20, paddingVertical: 12, borderRadius: 14, marginTop: 12 },
  retryButtonText: { fontFamily: 'Poppins-SemiBold', fontSize: 14, color: '#FFFFFF' },
  headerRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 20, paddingVertical: 12, backgroundColor: '#FFFFFF', borderBottomWidth: 1, borderBottomColor: '#E2E8F0' },
  backButton: { width: 40, height: 40, borderRadius: 12, backgroundColor: '#F0F5F7', justifyContent: 'center', alignItems: 'center' },
  headerTitle: { fontFamily: 'Poppins-Bold', fontSize: 18, color: '#162623' },
  scrollContent: { padding: 20, paddingBottom: 100 },
  waitingCard: { backgroundColor: '#FFFFFF', borderRadius: 24, padding: 24, alignItems: 'center', marginBottom: 16, borderWidth: 1, borderColor: '#E2E8F0', shadowColor: '#000', shadowOffset: { width: 0, height: 1 }, shadowOpacity: 0.03, shadowRadius: 3, elevation: 1 },
  waitingIconBox: { width: 72, height: 72, borderRadius: 36, backgroundColor: '#EBF4F4', justifyContent: 'center', alignItems: 'center', marginBottom: 16 },
  waitingTitle: { fontFamily: 'Poppins-Bold', fontSize: 20, color: '#162623', marginBottom: 6, textAlign: 'center' },
  waitingSubtitle: { fontFamily: 'Poppins-Regular', fontSize: 13, color: '#577877', textAlign: 'center', marginBottom: 16, lineHeight: 18 },
  statusPill: { flexDirection: 'row', alignItems: 'center', backgroundColor: '#EBF9F5', paddingHorizontal: 14, paddingVertical: 6, borderRadius: 20 },
  greenDot: { width: 8, height: 8, borderRadius: 4, backgroundColor: '#0F766E', marginRight: 8 },
  statusPillText: { fontFamily: 'Poppins-SemiBold', fontSize: 12, color: '#0F766E' },
  card: { backgroundColor: '#FFFFFF', borderRadius: 20, padding: 20, marginBottom: 16, borderWidth: 1, borderColor: '#E2E8F0', shadowColor: '#000', shadowOffset: { width: 0, height: 1 }, shadowOpacity: 0.03, shadowRadius: 3, elevation: 1 },
  cardSectionTitle: { fontFamily: 'Poppins-Bold', fontSize: 15, color: '#162623', marginBottom: 14 },
  consentText: { fontFamily: 'Poppins-Regular', fontSize: 13, color: '#577877', marginBottom: 14, lineHeight: 18 },
  consentButton: { backgroundColor: '#295255', borderRadius: 14, paddingVertical: 14, flexDirection: 'row', justifyContent: 'center', alignItems: 'center' },
  consentButtonText: { fontFamily: 'Poppins-SemiBold', fontSize: 14, color: '#FFFFFF' },
  checkRow: { flexDirection: 'row', alignItems: 'center', paddingVertical: 10, borderBottomWidth: 1, borderBottomColor: '#F0F5F7' },
  checkText: { fontFamily: 'Poppins-Medium', fontSize: 13, color: '#162623' },
  primaryActionButton: { backgroundColor: '#295255', borderRadius: 16, paddingVertical: 16, flexDirection: 'row', justifyContent: 'center', alignItems: 'center', width: '100%', marginBottom: 10 },
  primaryActionText: { fontFamily: 'Poppins-SemiBold', fontSize: 15, color: '#FFFFFF' },
  leaveButton: { width: '100%', backgroundColor: '#FEF2F2', borderRadius: 16, paddingVertical: 14, alignItems: 'center', borderWidth: 1, borderColor: '#FEE2E2' },
  leaveButtonText: { fontFamily: 'Poppins-SemiBold', fontSize: 14, color: '#D92D20' },
  callHeader: { marginHorizontal: 20, marginVertical: 10, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', backgroundColor: 'rgba(15, 23, 42, 0.85)', paddingVertical: 10, paddingHorizontal: 16, borderRadius: 16, borderWidth: 1, borderColor: 'rgba(255, 255, 255, 0.1)' },
  callHeaderBackBtn: { width: 40, height: 40, borderRadius: 12, backgroundColor: 'rgba(255, 255, 255, 0.15)', justifyContent: 'center', alignItems: 'center' },
  callHeaderTitle: { fontFamily: 'Poppins-Bold', fontSize: 16, color: '#FFFFFF' },
  modalBackdrop: { flex: 1, backgroundColor: 'rgba(0, 0, 0, 0.5)', justifyContent: 'center', alignItems: 'center', padding: 20 },
  modalCard: { backgroundColor: '#FFFFFF', borderRadius: 24, padding: 24, width: '100%', maxWidth: 400, alignItems: 'center', borderWidth: 1, borderColor: '#E2E8F0' },
  errorIconBox: { width: 80, height: 80, borderRadius: 40, backgroundColor: '#FEF2F2', justifyContent: 'center', alignItems: 'center', marginBottom: 16 },
  successIconBox: { width: 80, height: 80, borderRadius: 40, backgroundColor: '#EBF4F4', justifyContent: 'center', alignItems: 'center', marginBottom: 16 },
  modalTitle: { fontFamily: 'Poppins-Bold', fontSize: 20, color: '#162623', marginBottom: 6, textAlign: 'center' },
  modalSubtitle: { fontFamily: 'Poppins-Regular', fontSize: 13, color: '#577877', textAlign: 'center', marginBottom: 20, lineHeight: 18 },
  primaryModalButton: { width: '100%', borderRadius: 16, paddingVertical: 14, alignItems: 'center', marginBottom: 10 },
  primaryModalButtonText: { fontFamily: 'Poppins-SemiBold', fontSize: 14, color: '#FFFFFF' },
  secondaryModalButton: { width: '100%', backgroundColor: '#F0F5F7', borderRadius: 16, paddingVertical: 14, alignItems: 'center', borderWidth: 1, borderColor: '#E2E8F0' },
  secondaryModalButtonText: { fontFamily: 'Poppins-SemiBold', fontSize: 14, color: '#577877' },
  permissionCard: { backgroundColor: '#FFFFFF', borderRadius: 24, padding: 24, width: '100%', maxWidth: 400, alignItems: 'center', borderWidth: 1, borderColor: '#E2E8F0', shadowColor: '#000', shadowOffset: { width: 0, height: 2 }, shadowOpacity: 0.05, shadowRadius: 6, elevation: 3 },
  permissionIconBox: { width: 72, height: 72, borderRadius: 36, backgroundColor: '#FEF2F2', justifyContent: 'center', alignItems: 'center', marginBottom: 16 },
  settingsButton: { width: '100%', backgroundColor: '#EBF4F4', borderRadius: 16, paddingVertical: 14, alignItems: 'center', borderWidth: 1, borderColor: '#C2DADB', marginBottom: 10 },
  settingsButtonText: { fontFamily: 'Poppins-SemiBold', fontSize: 14, color: '#295255' },
});
