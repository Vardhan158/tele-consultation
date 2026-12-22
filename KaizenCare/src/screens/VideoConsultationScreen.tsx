import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
  SafeAreaView,
  Alert,
  ActivityIndicator,
} from 'react-native';
import { apiClient } from '../api/client';

export default function VideoConsultationScreen({ route, navigation }: any) {
  const { appointmentId } = route.params || {};
  const [loading, setLoading] = useState(true);
  const [teleconsentActive, setTeleconsentActive] = useState(false);
  const [signed, setSigned] = useState(false);

  useEffect(() => {
    const checkTeleconsent = async () => {
      try {
        const res = await apiClient.get(
          `/patient/consultations/${appointmentId}/teleconsent/active`,
        );
        if (res.data) {
          setTeleconsentActive(true);
          setSigned(res.data.signed || false);
        }
      } catch {
        // No active teleconsent or optional
      } finally {
        setLoading(false);
      }
    };
    checkTeleconsent();
  }, [appointmentId]);

  const handleSignTeleconsent = async () => {
    try {
      await apiClient.post(
        `/patient/consultations/${appointmentId}/teleconsent/sign`,
        { signature: 'Patient Digital Signature' },
      );
      setSigned(true);
      Alert.alert('Success', 'Teleconsent signed successfully.');
    } catch (err: any) {
      Alert.alert('Error', err.message || 'Unable to sign teleconsent.');
    }
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <ActivityIndicator size="large" color="#0284c7" />
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.container}>
      <View style={styles.videoPlaceholder}>
        <Text style={styles.videoPlaceholderText}>
          📹 Video Stream Simulation
        </Text>
        <Text style={styles.appointmentIdText}>
          Appointment ID: {appointmentId}
        </Text>
      </View>

      {teleconsentActive && !signed && (
        <View style={styles.consentCard}>
          <Text style={styles.consentTitle}>Teleconsent Required</Text>
          <Text style={styles.consentDesc}>
            Please review and sign the teleconsultation consent form to proceed
            with the video consultation.
          </Text>
          <TouchableOpacity
            style={styles.signButton}
            onPress={handleSignTeleconsent}
          >
            <Text style={styles.signButtonText}>Sign Teleconsent</Text>
          </TouchableOpacity>
        </View>
      )}

      <View style={styles.controls}>
        <TouchableOpacity
          style={styles.hangupButton}
          onPress={() => navigation.goBack()}
        >
          <Text style={styles.hangupText}>End Call / Leave</Text>
        </TouchableOpacity>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0f172a',
    justifyContent: 'space-between',
  },
  centerContainer: {
    flex: 1,
    justifyContent: 'center',
    alignItems: 'center',
    backgroundColor: '#0f172a',
  },
  videoPlaceholder: {
    flex: 1,
    justifyContent: 'center',
    alignItems: 'center',
    padding: 20,
  },
  videoPlaceholderText: {
    color: '#fff',
    fontSize: 22,
    fontWeight: 'bold',
    marginBottom: 8,
  },
  appointmentIdText: { color: '#94a3b8', fontSize: 14 },
  consentCard: {
    backgroundColor: '#1e293b',
    margin: 20,
    borderRadius: 12,
    padding: 20,
    borderWidth: 1,
    borderColor: '#334155',
  },
  consentTitle: {
    fontSize: 18,
    fontWeight: 'bold',
    color: '#f8fafc',
    marginBottom: 8,
  },
  consentDesc: { fontSize: 14, color: '#94a3b8', marginBottom: 16 },
  signButton: {
    backgroundColor: '#0284c7',
    borderRadius: 8,
    paddingVertical: 12,
    alignItems: 'center',
  },
  signButtonText: { color: '#fff', fontWeight: 'bold', fontSize: 16 },
  controls: { padding: 20, alignItems: 'center' },
  hangupButton: {
    backgroundColor: '#ef4444',
    borderRadius: 30,
    paddingHorizontal: 30,
    paddingVertical: 14,
  },
  hangupText: { color: '#fff', fontWeight: 'bold', fontSize: 16 },
});
