import React, { useEffect, useState, useCallback, useMemo } from 'react';
import {
  View,
  Text,
  FlatList,
  TouchableOpacity,
  StyleSheet,
  ActivityIndicator,
  RefreshControl,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  Calendar,
  Clock,
  Video,
  CheckCircle2,
  XCircle,
  ChevronRight,
  AlertCircle,
  RefreshCw,
  ShieldCheck,
} from 'lucide-react-native';
import { apiClient } from '../../../api/client';
import { Appointment } from '../../../types';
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

function canJoinConsultation(appointment: Appointment): boolean {
  try {
    const now = new Date().getTime();
    const start = new Date(appointment.starts_at).getTime();
    const end = appointment.ends_at
      ? new Date(appointment.ends_at).getTime()
      : start + 60 * 60 * 1000;
    const windowBefore = 30 * 60 * 1000;
    return now >= start - windowBefore && now <= end;
  } catch {
    return false;
  }
}

const TABS = ['Upcoming', 'Completed', 'Cancelled'];

export default function AppointmentsScreen({ navigation }: any) {
  const [appointments, setAppointments] = useState<Appointment[]>([]);
  const [activeTab, setActiveTab] = useState('Upcoming');
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchAppointments = useCallback(async (isRefresh = false) => {
    try {
      if (isRefresh) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError(null);
      const res = await apiClient.get('/patient/appointments');
      setAppointments(res.data || []);
    } catch (err: any) {
      setError(err?.message || 'Failed to load appointments.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    fetchAppointments();
  }, [fetchAppointments]);

  const filteredAppointments = useMemo(() => {
    const filtered = appointments.filter(apt => {
      const status = (apt.status || '').toLowerCase();
      if (activeTab === 'Upcoming') {
        return [
          'scheduled',
          'confirmed',
          'in_progress',
          'pending_payment',
          'checked_in',
        ].includes(status);
      }
      if (activeTab === 'Completed') {
        return status === 'completed';
      }
      if (activeTab === 'Cancelled') {
        return status === 'cancelled';
      }
      return true;
    });

    return filtered.sort((a, b) => {
      const timeA = new Date(a.starts_at).getTime();
      const timeB = new Date(b.starts_at).getTime();
      if (activeTab === 'Upcoming') {
        return timeA - timeB; // Nearest appointment time first
      } else {
        return timeB - timeA; // Most recent first
      }
    });
  }, [appointments, activeTab]);

  if (loading && !refreshing) {
    return (
      <SafeAreaView
        style={styles.centerContainer}
        edges={['top', 'left', 'right']}
      >
        <ActivityIndicator size="large" color="#295255" />
        <Text style={styles.loadingText}>Loading visits...</Text>
      </SafeAreaView>
    );
  }

  if (error && !appointments.length) {
    return (
      <SafeAreaView
        style={styles.centerContainer}
        edges={['top', 'left', 'right']}
      >
        <AlertCircle color="#D92D20" size={48} />
        <Text style={styles.errorTitle}>Unable to connect</Text>
        <Text style={styles.errorText}>{error}</Text>
        <TouchableOpacity
          style={styles.retryButton}
          onPress={() => fetchAppointments()}
        >
          <RefreshCw color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
          <Text style={styles.retryButtonText}>Try Again</Text>
        </TouchableOpacity>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.screen} edges={['top', 'left', 'right']}>
      {/* Header */}
      <View style={styles.headerContainer}>
        <Text style={styles.headerTitle}>My Visits</Text>
        <Text style={styles.headerSubtitle}>
          Manage your scheduled and past consultations
        </Text>

        {/* Filter Tabs */}
        <View style={styles.tabsRow}>
          {TABS.map(tab => {
            const isSelected = activeTab === tab;
            return (
              <TouchableOpacity
                key={tab}
                style={[styles.tabChip, isSelected && styles.selectedTabChip]}
                onPress={() => setActiveTab(tab)}
              >
                <Text
                  style={[
                    styles.tabChipText,
                    isSelected && styles.selectedTabChipText,
                  ]}
                >
                  {tab}
                </Text>
              </TouchableOpacity>
            );
          })}
        </View>
      </View>

      {/* Appointment List */}
      <FlatList
        data={filteredAppointments}
        keyExtractor={item => item.id}
        contentContainerStyle={styles.listContent}
        showsVerticalScrollIndicator={false}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => fetchAppointments(true)}
            tintColor="#295255"
          />
        }
        ListEmptyComponent={
          <View style={styles.emptyContainer}>
            <Calendar color="#94A3B8" size={48} style={{ marginBottom: 12 }} />
            <Text style={styles.emptyTitle}>
              No {activeTab.toLowerCase()} visits
            </Text>
            <Text style={styles.emptySubtitle}>
              {activeTab === 'Upcoming'
                ? 'You have no scheduled consultations at this time.'
                : `You have no ${activeTab.toLowerCase()} appointments.`}
            </Text>
          </View>
        }
        renderItem={({ item }) => {
          const rawName = item.doctor?.full_name || item.doctor_name || '';
          const docName = getCleanDoctorName(rawName);
          const initials = getDoctorInitials(rawName);
          const specialty = item.doctor?.specialty || item.specialty || '';
          const consultationType =
            item.appointment_type || item.type || 'Video';
          const totalPaise =
            item.total_payable_paise ||
            (item.base_fee_paise || 0) + (item.platform_fee_paise || 0) ||
            item.fee ||
            0;
          const totalPaid =
            totalPaise > 1000 ? Math.round(totalPaise / 100) : totalPaise;
          const joinEnabled = canJoinConsultation(item);
          const isUpcoming = [
            'scheduled',
            'confirmed',
            'in_progress',
            'pending_payment',
            'checked_in',
          ].includes(item.status);

          return (
            <TouchableOpacity
              style={styles.appointmentCard}
              onPress={() =>
                navigation.navigate('AppointmentDetails', {
                  appointmentId: item.id,
                  appointment: item,
                })
              }
            >
              <View style={styles.cardHeaderRow}>
                <View style={styles.doctorInfoRow}>
                  <View style={styles.avatarPlaceholder}>
                    <Text style={styles.avatarInitials}>{initials}</Text>
                  </View>
                  <View style={{ flex: 1 }}>
                    <Text style={styles.doctorName} numberOfLines={1}>
                      {docName}
                    </Text>
                    {specialty ? (
                      <Text style={styles.specialtyText} numberOfLines={1}>
                        {specialty}
                      </Text>
                    ) : null}
                    <Text style={styles.consultationTypeText} numberOfLines={1}>
                      Type: {consultationType}
                    </Text>
                  </View>
                </View>

                <View
                  style={[
                    styles.statusBadge,
                    item.status === 'completed'
                      ? styles.completedBadge
                      : item.status === 'cancelled'
                      ? styles.cancelledBadge
                      : styles.scheduledBadge,
                  ]}
                >
                  <Text
                    style={[
                      styles.statusText,
                      item.status === 'completed'
                        ? styles.completedText
                        : item.status === 'cancelled'
                        ? styles.cancelledText
                        : styles.scheduledText,
                    ]}
                  >
                    {item.status.replace('_', ' ')}
                  </Text>
                </View>
              </View>

              <View style={styles.timeRow}>
                <Clock color="#577877" size={15} style={{ marginRight: 6 }} />
                <Text style={styles.timeText}>
                  {formatAppointmentDate(item.starts_at)}
                </Text>
              </View>

              <View style={styles.cardFooterRow}>
                <View style={styles.paymentInfo}>
                  <ShieldCheck
                    color={
                      item.payment_status === 'captured' ? '#0F766E' : '#B45309'
                    }
                    size={14}
                    style={{ marginRight: 4 }}
                  />
                  <Text style={styles.feeText}>₹{totalPaid}</Text>
                </View>

                <View style={styles.actionRow}>
                  {isUpcoming && joinEnabled && (
                    <TouchableOpacity
                      style={styles.miniJoinButton}
                      onPress={e => {
                        e.stopPropagation();
                        navigation.navigate('VideoConsultation', {
                          appointmentId: item.id,
                        });
                      }}
                    >
                      <Video
                        color="#FFFFFF"
                        size={14}
                        style={{ marginRight: 4 }}
                      />
                      <Text style={styles.miniJoinText}>Join</Text>
                    </TouchableOpacity>
                  )}
                  <ChevronRight color="#295255" size={18} />
                </View>
              </View>
            </TouchableOpacity>
          );
        }}
      />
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
  headerContainer: {
    backgroundColor: '#FFFFFF',
    paddingHorizontal: 20,
    paddingTop: 16,
    paddingBottom: 16,
    borderBottomWidth: 1,
    borderBottomColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.03,
    shadowRadius: 3,
    elevation: 1,
  },
  headerTitle: {
    fontFamily: 'Poppins-Bold',
    fontSize: 22,
    color: '#162623',
    marginBottom: 2,
  },
  headerSubtitle: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
    marginBottom: 14,
  },
  tabsRow: { flexDirection: 'row', gap: 8 },
  tabChip: {
    flex: 1,
    backgroundColor: '#F0F5F7',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    paddingVertical: 10,
    borderRadius: 12,
    alignItems: 'center',
  },
  selectedTabChip: { backgroundColor: '#295255', borderColor: '#295255' },
  tabChipText: { fontFamily: 'Poppins-Medium', fontSize: 13, color: '#577877' },
  selectedTabChipText: { color: '#FFFFFF' },
  listContent: { padding: 20, paddingBottom: 100 },
  appointmentCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 20,
    padding: 18,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.03,
    shadowRadius: 3,
    elevation: 1,
  },
  cardHeaderRow: {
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
  avatarPlaceholder: {
    width: 44,
    height: 44,
    borderRadius: 22,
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
  doctorName: {
    fontFamily: 'Poppins-Bold',
    fontSize: 15,
    color: '#162623',
    marginBottom: 2,
  },
  specialtyText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 12,
    color: '#295255',
    marginBottom: 1,
  },
  consultationTypeText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 11,
    color: '#577877',
  },
  statusBadge: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 8 },
  scheduledBadge: { backgroundColor: '#EBF4F4' },
  completedBadge: { backgroundColor: '#EBF9F5' },
  cancelledBadge: { backgroundColor: '#FEF2F2' },
  statusText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 11,
    textTransform: 'uppercase',
  },
  scheduledText: { color: '#295255' },
  completedText: { color: '#0F766E' },
  cancelledText: { color: '#D92D20' },
  timeRow: { flexDirection: 'row', alignItems: 'center', marginBottom: 14 },
  timeText: { fontFamily: 'Poppins-Medium', fontSize: 13, color: '#577877' },
  cardFooterRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    borderTopWidth: 1,
    borderTopColor: '#F0F5F7',
    paddingTop: 12,
  },
  paymentInfo: { flexDirection: 'row', alignItems: 'center' },
  feeText: { fontFamily: 'Poppins-Bold', fontSize: 14, color: '#162623' },
  actionRow: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  miniJoinButton: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#0F766E',
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 10,
  },
  miniJoinText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 12,
    color: '#FFFFFF',
  },
  emptyContainer: {
    alignItems: 'center',
    justifyContent: 'center',
    paddingVertical: 48,
  },
  emptyTitle: {
    fontFamily: 'Poppins-Bold',
    fontSize: 17,
    color: '#162623',
    marginBottom: 4,
  },
  emptySubtitle: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
    textAlign: 'center',
    paddingHorizontal: 20,
  },
});
