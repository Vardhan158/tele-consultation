import React, { useState, useCallback, useMemo } from 'react';
import {
  View,
  Text,
  ScrollView,
  TextInput,
  TouchableOpacity,
  RefreshControl,
  StyleSheet,
  ActivityIndicator,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from '@react-navigation/native';
import {
  Bell,
  Search,
  Calendar,
  Pill,
  Users,
  ShieldCheck,
  Video,
  Stethoscope,
  AlertCircle,
  RefreshCw,
  Clock,
} from 'lucide-react-native';
import { apiClient } from '../../../api/client';
import { useAuthStore } from '../../../store/authStore';
import { Appointment, UserProfile } from '../../../types';
import {
  getCleanDoctorName,
  getDoctorInitials,
} from '../../../utils/doctorFormatting';

function formatAppointmentDate(isoString: string): string {
  try {
    const date = new Date(isoString);
    const day = String(date.getDate()).padStart(2, '0');
    const month = date.toLocaleString('en-US', { month: 'short' });
    const year = date.getFullYear();
    const time = date.toLocaleString('en-US', {
      hour: 'numeric',
      minute: '2-digit',
      hour12: true,
    });
    return `${day} ${month} ${year}, ${time}`;
  } catch {
    return isoString;
  }
}

export default function DashboardScreen({ navigation }: any) {
  const authUser = useAuthStore(state => state.user);
  const [patient, setPatient] = useState<UserProfile | null>(authUser);
  const [appointments, setAppointments] = useState<Appointment[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');

  const fetchData = useCallback(
    async (isRefresh = false) => {
      try {
        if (isRefresh) {
          setRefreshing(true);
        } else {
          setLoading(true);
        }
        setError(null);

        const [profileRes, apptRes] = await Promise.all([
          apiClient.get('/patient/profile').catch(() => ({ data: authUser })),
          apiClient.get('/patient/appointments').catch(() => ({ data: [] })),
        ]);

        if (profileRes?.data) {
          setPatient(profileRes.data);
        }
        setAppointments(apptRes?.data || []);
      } catch (err: any) {
        setError(err?.message || 'Failed to load dashboard data.');
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [authUser],
  );

  useFocusEffect(
    useCallback(() => {
      fetchData();
    }, [fetchData]),
  );

  const upcomingAppt = useMemo(() => {
    const eligible = appointments.filter(apt => {
      const status = (apt.status || '').toLowerCase();
      return [
        'scheduled',
        'confirmed',
        'in_progress',
        'pending_payment',
        'checked_in',
      ].includes(status);
    });

    eligible.sort((a, b) => {
      const timeA = new Date(a.starts_at).getTime();
      const timeB = new Date(b.starts_at).getTime();
      return timeA - timeB; // Nearest appointment time first
    });

    return eligible[0] || null;
  }, [appointments]);

  if (loading && !refreshing) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <ActivityIndicator size="large" color="#295255" />
        <Text style={styles.loadingText}>Loading your health portal...</Text>
      </SafeAreaView>
    );
  }

  if (error && !appointments.length && !patient) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <AlertCircle color="#D92D20" size={48} />
        <Text style={styles.errorTitle}>Unable to connect</Text>
        <Text style={styles.errorText}>{error}</Text>
        <TouchableOpacity
          style={styles.retryButton}
          onPress={() => fetchData()}
        >
          <RefreshCw color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
          <Text style={styles.retryButtonText}>Try Again</Text>
        </TouchableOpacity>
      </SafeAreaView>
    );
  }

  const displayName = patient?.full_name || authUser?.full_name || 'Patient';

  return (
    <SafeAreaView style={styles.screen} edges={['top', 'left', 'right']}>
      <ScrollView
        contentContainerStyle={styles.scrollContent}
        showsVerticalScrollIndicator={false}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => fetchData(true)}
            tintColor="#295255"
          />
        }
      >
        {/* Header */}
        <View style={styles.header}>
          <View style={styles.headerTextContainer}>
            <Text style={styles.welcomeSubtitle}>Welcome back,</Text>
            <Text style={styles.welcomeTitle} numberOfLines={1}>
              {displayName}
            </Text>
          </View>
          <TouchableOpacity
            style={styles.notificationButton}
            onPress={() => navigation.navigate('Notifications')}
            accessibilityLabel="Notifications"
            accessibilityRole="button"
          >
            <Bell color="#295255" size={22} />
          </TouchableOpacity>
        </View>

        {/* Search & Find Doctor Card Banner */}
        <View style={styles.bannerCard}>
          <Text style={styles.bannerHeading}>How can we help you today?</Text>
          <View style={styles.searchBox}>
            <Search color="#577877" size={20} style={styles.searchIcon} />
            <TextInput
              style={styles.searchInput}
              placeholder="Search doctors or specialties"
              placeholderTextColor="#577877"
              value={searchQuery}
              onChangeText={setSearchQuery}
              onSubmitEditing={() => navigation.navigate('FindDoctors')}
            />
          </View>
          <TouchableOpacity
            style={styles.findDoctorButton}
            onPress={() => navigation.navigate('FindDoctors')}
            accessibilityRole="button"
          >
            <Stethoscope color="#FFFFFF" size={20} style={{ marginRight: 8 }} />
            <Text style={styles.findDoctorButtonText}>Find a Specialist</Text>
          </TouchableOpacity>
        </View>

        {/* Quick Actions */}
        <View style={styles.sectionContainer}>
          <Text style={styles.sectionTitle}>Quick actions</Text>
          <View style={styles.quickActionsGrid}>
            <TouchableOpacity
              style={styles.actionCard}
              onPress={() => navigation.navigate('Appointments')}
            >
              <View
                style={[styles.actionIconBox, { backgroundColor: '#EBF4F4' }]}
              >
                <Calendar color="#295255" size={24} />
              </View>
              <Text style={styles.actionTitle}>Appointments</Text>
              <Text style={styles.actionSubtitle}>Visits & History</Text>
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.actionCard}
              onPress={() => navigation.navigate('Prescriptions')}
            >
              <View
                style={[styles.actionIconBox, { backgroundColor: '#EBF9F5' }]}
              >
                <Pill color="#0F766E" size={24} />
              </View>
              <Text style={styles.actionTitle}>Prescriptions</Text>
              <Text style={styles.actionSubtitle}>Active meds & Rx</Text>
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.actionCard}
              onPress={() => navigation.navigate('FamilyMembers')}
            >
              <View
                style={[styles.actionIconBox, { backgroundColor: '#EEF2FF' }]}
              >
                <Users color="#4F46E5" size={24} />
              </View>
              <Text style={styles.actionTitle}>Family Members</Text>
              <Text style={styles.actionSubtitle}>Manage dependents</Text>
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.actionCard}
              onPress={() => navigation.navigate('Insurance')}
            >
              <View
                style={[styles.actionIconBox, { backgroundColor: '#FDF4FF' }]}
              >
                <ShieldCheck color="#9333EA" size={24} />
              </View>
              <Text style={styles.actionTitle}>Insurance</Text>
              <Text style={styles.actionSubtitle}>Coverage & claims</Text>
            </TouchableOpacity>
          </View>
        </View>

        {/* Upcoming Appointments */}
        <View style={styles.sectionContainer}>
          <View style={styles.sectionHeaderRow}>
            <Text style={styles.sectionTitle}>Upcoming appointment</Text>
            <TouchableOpacity
              onPress={() => navigation.navigate('Appointments')}
            >
              <Text style={styles.seeAllText}>View all</Text>
            </TouchableOpacity>
          </View>

          {upcomingAppt ? (
            <View style={styles.appointmentCard}>
              <View style={styles.apptHeaderRow}>
                <View style={styles.doctorInfoRow}>
                  <View style={styles.doctorAvatarBox}>
                    <Text style={styles.avatarInitials}>
                      {getDoctorInitials(
                        upcomingAppt.doctor?.full_name ||
                          upcomingAppt.doctor_name,
                      )}
                    </Text>
                  </View>
                  <View style={{ flex: 1 }}>
                    <Text style={styles.doctorName} numberOfLines={1}>
                      {getCleanDoctorName(
                        upcomingAppt.doctor?.full_name ||
                          upcomingAppt.doctor_name,
                      )}
                    </Text>
                    <Text style={styles.doctorSpecialty} numberOfLines={1}>
                      {upcomingAppt.doctor?.specialty ||
                        upcomingAppt.specialty ||
                        'General Consultation'}
                    </Text>
                  </View>
                </View>
                <View style={styles.statusBadge}>
                  <Text style={styles.statusText}>
                    {upcomingAppt.status.replace('_', ' ')}
                  </Text>
                </View>
              </View>

              <View style={styles.apptTimeRow}>
                <Clock color="#577877" size={16} style={{ marginRight: 6 }} />
                <Text style={styles.apptTimeText}>
                  {formatAppointmentDate(upcomingAppt.starts_at)}
                </Text>
              </View>

              <View style={styles.paymentStatusRow}>
                <ShieldCheck
                  color={
                    upcomingAppt.payment_status === 'captured'
                      ? '#0F766E'
                      : '#B45309'
                  }
                  size={14}
                  style={{ marginRight: 4 }}
                />
                <Text
                  style={[
                    styles.paymentStatusText,
                    {
                      color:
                        upcomingAppt.payment_status === 'captured'
                          ? '#0F766E'
                          : '#B45309',
                    },
                  ]}
                >
                  Payment:{' '}
                  {upcomingAppt.payment_status === 'captured'
                    ? 'Paid'
                    : 'Pending'}
                </Text>
              </View>

              <TouchableOpacity
                style={styles.joinButton}
                onPress={() =>
                  navigation.navigate('VideoConsultation', {
                    appointmentId: upcomingAppt.id,
                  })
                }
              >
                <Video color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
                <Text style={styles.joinButtonText}>
                  Join Secure Video Consultation
                </Text>
              </TouchableOpacity>
            </View>
          ) : (
            <View style={styles.emptyCard}>
              <Calendar
                color="#94A3B8"
                size={36}
                style={{ marginBottom: 10 }}
              />
              <Text style={styles.emptyTitle}>No upcoming appointments</Text>
              <Text style={styles.emptySubtitle}>
                Book a consultation with our verified specialists anytime.
              </Text>
              <TouchableOpacity
                style={styles.bookNowButton}
                onPress={() => navigation.navigate('FindDoctors')}
              >
                <Text style={styles.bookNowButtonText}>Book Appointment</Text>
              </TouchableOpacity>
            </View>
          )}
        </View>
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: '#F0F5F7' },
  centerContainer: {
    flex: 1,
    justifyContent: 'center',
    alignItems: 'center',
    backgroundColor: '#F0F5F7',
    padding: 20,
  },
  loadingText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 14,
    color: '#577877',
    marginTop: 12,
  },
  errorTitle: {
    fontFamily: 'Poppins-Bold',
    fontSize: 18,
    color: '#162623',
    marginTop: 12,
  },
  errorText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
    textAlign: 'center',
    marginVertical: 8,
  },
  retryButton: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#295255',
    paddingHorizontal: 20,
    paddingVertical: 12,
    borderRadius: 14,
    marginTop: 12,
  },
  retryButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#FFFFFF',
  },
  scrollContent: { padding: 20, paddingBottom: 140 },
  header: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 20,
  },
  headerTextContainer: { flex: 1, marginRight: 12 },
  welcomeSubtitle: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
  },
  welcomeTitle: { fontFamily: 'Poppins-Bold', fontSize: 22, color: '#162623' },
  notificationButton: {
    width: 44,
    height: 44,
    borderRadius: 22,
    backgroundColor: '#FFFFFF',
    justifyContent: 'center',
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.02,
    shadowRadius: 2,
    elevation: 1,
  },
  bannerCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 24,
    padding: 20,
    marginBottom: 20,
    borderWidth: 1,
    borderColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.03,
    shadowRadius: 3,
    elevation: 1,
  },
  bannerHeading: {
    fontFamily: 'Poppins-Bold',
    fontSize: 18,
    color: '#162623',
    marginBottom: 14,
  },
  searchBox: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#F0F5F7',
    borderRadius: 14,
    paddingHorizontal: 14,
    paddingVertical: 12,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: '#E2E8F0',
  },
  searchIcon: { marginRight: 10 },
  searchInput: {
    flex: 1,
    fontFamily: 'Poppins-Regular',
    fontSize: 14,
    color: '#162623',
    padding: 0,
  },
  findDoctorButton: {
    backgroundColor: '#295255',
    borderRadius: 16,
    paddingVertical: 14,
    flexDirection: 'row',
    justifyContent: 'center',
    alignItems: 'center',
    shadowColor: '#295255',
    shadowOffset: { width: 0, height: 3 },
    shadowOpacity: 0.15,
    shadowRadius: 4,
    elevation: 2,
  },
  findDoctorButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 15,
    color: '#FFFFFF',
  },
  sectionContainer: { marginBottom: 20 },
  sectionHeaderRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 12,
  },
  sectionTitle: {
    fontFamily: 'Poppins-Bold',
    fontSize: 17,
    color: '#162623',
    marginBottom: 12,
  },
  seeAllText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 13,
    color: '#295255',
  },
  quickActionsGrid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    justifyContent: 'space-between',
  },
  actionCard: {
    width: '48%',
    backgroundColor: '#FFFFFF',
    borderRadius: 18,
    padding: 16,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: '#E2E8F0',
    alignItems: 'flex-start',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.02,
    shadowRadius: 2,
    elevation: 1,
  },
  actionIconBox: {
    width: 44,
    height: 44,
    borderRadius: 14,
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: 12,
  },
  actionTitle: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#162623',
    marginBottom: 2,
  },
  actionSubtitle: {
    fontFamily: 'Poppins-Regular',
    fontSize: 11,
    color: '#577877',
  },
  appointmentCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 20,
    padding: 18,
    borderWidth: 1,
    borderColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.03,
    shadowRadius: 3,
    elevation: 1,
  },
  apptHeaderRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'flex-start',
    marginBottom: 12,
  },
  doctorInfoRow: {
    flexDirection: 'row',
    alignItems: 'center',
    flex: 1,
    marginRight: 8,
  },
  doctorAvatarBox: {
    width: 44,
    height: 44,
    borderRadius: 14,
    backgroundColor: '#295255',
    justifyContent: 'center',
    alignItems: 'center',
    marginRight: 12,
  },
  avatarInitials: {
    fontFamily: 'Poppins-Bold',
    fontSize: 16,
    color: '#FFFFFF',
  },
  doctorName: { fontFamily: 'Poppins-Bold', fontSize: 15, color: '#162623' },
  doctorSpecialty: {
    fontFamily: 'Poppins-Regular',
    fontSize: 12,
    color: '#577877',
  },
  statusBadge: {
    backgroundColor: '#EBF4F4',
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 8,
  },
  statusText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 11,
    color: '#295255',
    textTransform: 'uppercase',
  },
  apptTimeRow: { flexDirection: 'row', alignItems: 'center', marginBottom: 6 },
  apptTimeText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 13,
    color: '#577877',
  },
  paymentStatusRow: {
    flexDirection: 'row',
    alignItems: 'center',
    marginBottom: 14,
  },
  paymentStatusText: { fontFamily: 'Poppins-SemiBold', fontSize: 12 },
  joinButton: {
    backgroundColor: '#295255',
    borderRadius: 14,
    paddingVertical: 13,
    flexDirection: 'row',
    justifyContent: 'center',
    alignItems: 'center',
    shadowColor: '#295255',
    shadowOffset: { width: 0, height: 2 },
    shadowOpacity: 0.12,
    shadowRadius: 3,
    elevation: 2,
  },
  joinButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#FFFFFF',
  },
  emptyCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 20,
    padding: 24,
    borderWidth: 1,
    borderColor: '#E2E8F0',
    alignItems: 'center',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.02,
    shadowRadius: 2,
    elevation: 1,
  },
  emptyTitle: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 15,
    color: '#162623',
    marginBottom: 4,
  },
  emptySubtitle: {
    fontFamily: 'Poppins-Regular',
    fontSize: 12,
    color: '#577877',
    textAlign: 'center',
    marginBottom: 16,
  },
  bookNowButton: {
    backgroundColor: '#EBF4F4',
    paddingHorizontal: 16,
    paddingVertical: 10,
    borderRadius: 12,
  },
  bookNowButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 13,
    color: '#295255',
  },
});
