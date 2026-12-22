import React, { useEffect, useState, useCallback, useMemo } from 'react';
import {
  View,
  Text,
  ScrollView,
  TouchableOpacity,
  StyleSheet,
  ActivityIndicator,
  Modal,
  TextInput,
  Image,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  ArrowLeft,
  Calendar,
  Clock,
  Video,
  CheckCircle2,
  XCircle,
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

function formatSlotTime(isoString: string): string {
  try {
    const date = new Date(isoString);
    return date.toLocaleString('en-US', {
      hour: 'numeric',
      minute: '2-digit',
      hour12: true,
    });
  } catch {
    return isoString;
  }
}

function formatDateTab(dateString: string): string {
  try {
    const date = new Date(dateString);
    return date.toLocaleDateString('en-US', {
      weekday: 'short',
      month: 'short',
      day: 'numeric',
    });
  } catch {
    return dateString;
  }
}

function canJoinConsultation(appointment: Appointment): boolean {
  try {
    const now = new Date().getTime();
    const start = new Date(appointment.starts_at).getTime();
    const end = appointment.ends_at
      ? new Date(appointment.ends_at).getTime()
      : start + 60 * 60 * 1000;
    const windowBefore = 30 * 60 * 1000; // 30 mins before start
    return now >= start - windowBefore && now <= end;
  } catch {
    return false;
  }
}

export default function AppointmentDetailsScreen({ route, navigation }: any) {
  const { appointmentId, appointment: initialAppointment } = route.params || {};
  const [appointment, setAppointment] = useState<Appointment | null>(
    initialAppointment || null,
  );
  const [loading, setLoading] = useState(!initialAppointment);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  // Custom cancel modal states
  const [cancelModalVisible, setCancelModalVisible] = useState(false);
  const [cancelReason, setCancelReason] = useState(
    'Patient requested cancellation',
  );
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [cancelSuccessModalVisible, setCancelSuccessModalVisible] =
    useState(false);

  // Custom reschedule modal states
  const [rescheduleModalVisible, setRescheduleModalVisible] = useState(false);
  const [availability, setAvailability] = useState<any[]>([]);
  const [availabilityLoading, setAvailabilityLoading] = useState(false);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [selectedSlot, setSelectedSlot] = useState<any | null>(null);
  const [rescheduleError, setRescheduleError] = useState<string | null>(null);

  const fetchAppointmentDetails = useCallback(async () => {
    if (!appointmentId) return;
    try {
      setLoading(true);
      setError(null);
      const res = await apiClient.get('/patient/appointments');
      const list: Appointment[] = res.data || [];
      const found = list.find(a => a.id === appointmentId);
      if (found) {
        setAppointment(found);
      } else {
        setError('Appointment details not found.');
      }
    } catch (err: any) {
      setError(err?.message || 'Failed to load appointment details.');
    } finally {
      setLoading(false);
    }
  }, [appointmentId]);

  useEffect(() => {
    if (!appointment && appointmentId) {
      fetchAppointmentDetails();
    }
  }, [appointment, appointmentId, fetchAppointmentDetails]);

  const handleCancelAppointment = async () => {
    if (!appointment) return;
    try {
      setSubmitting(true);
      setCancelError(null);
      await apiClient.post(`/patient/appointments/${appointment.id}/cancel`, {
        reason: cancelReason.trim() || 'Patient requested cancellation',
      });
      setCancelModalVisible(false);
      setCancelSuccessModalVisible(true);
      await fetchAppointmentDetails();
    } catch (err: any) {
      setCancelError(err?.message || 'Unable to cancel appointment.');
    } finally {
      setSubmitting(false);
    }
  };

  const openRescheduleModal = async () => {
    setRescheduleError(null);
    setSelectedSlot(null);
    setSelectedDate(null);
    setRescheduleModalVisible(true);
    if (appointment?.doctor_id) {
      try {
        setAvailabilityLoading(true);
        let res;
        try {
          res = await apiClient.get(
            `/api/v1/patient/doctors/${appointment.doctor_id}/availability`,
          );
        } catch {
          res = await apiClient.get(
            `/patient/doctors/${appointment.doctor_id}/availability`,
          );
        }
        const slots = res.data || [];
        const now = Date.now();
        const validSlots = slots.filter((slot: any) => {
          const slotTime = slot.starts_at || slot;
          const status = (slot.status || 'available').toLowerCase();
          const isAvailable = ![
            'booked',
            'reserved',
            'blocked',
            'expired',
          ].includes(status);
          return isAvailable && new Date(slotTime).getTime() > now;
        });
        setAvailability(validSlots);
        if (validSlots.length > 0) {
          const firstDate = new Date(
            validSlots[0].starts_at || validSlots[0],
          ).toDateString();
          setSelectedDate(firstDate);
        }
      } catch (err: any) {
        console.error('Error fetching availability for reschedule', err);
        setAvailability([]);
      } finally {
        setAvailabilityLoading(false);
      }
    }
  };

  const uniqueDates = useMemo(() => {
    const datesSet = new Set<string>();
    availability.forEach(slot => {
      const timeStr = slot.starts_at || slot;
      const dStr = new Date(timeStr).toDateString();
      datesSet.add(dStr);
    });
    return Array.from(datesSet);
  }, [availability]);

  const slotsForSelectedDate = useMemo(() => {
    if (!selectedDate) return [];
    return availability.filter(slot => {
      const timeStr = slot.starts_at || slot;
      return new Date(timeStr).toDateString() === selectedDate;
    });
  }, [availability, selectedDate]);

  const handleRescheduleAppointment = async () => {
    if (!appointment || !selectedSlot) {
      return;
    }
    const slotStartsAt = selectedSlot.starts_at || selectedSlot;
    try {
      setSubmitting(true);
      setRescheduleError(null);
      await apiClient.post(
        `/patient/appointments/${appointment.id}/reschedule`,
        {
          starts_at: slotStartsAt,
        },
      );
      setRescheduleModalVisible(false);
      setSelectedSlot(null);
      await fetchAppointmentDetails();
    } catch (err: any) {
      setRescheduleError(err?.message || 'Unable to reschedule appointment.');
    } finally {
      setSubmitting(false);
    }
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <ActivityIndicator size="large" color="#295255" />
        <Text style={styles.loadingText}>Loading appointment details...</Text>
      </SafeAreaView>
    );
  }

  if (error && !appointment) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <AlertCircle color="#D92D20" size={48} />
        <Text style={styles.errorTitle}>Details Unavailable</Text>
        <Text style={styles.errorText}>
          {error || 'Appointment record could not be loaded.'}
        </Text>
        <TouchableOpacity
          style={styles.retryButton}
          onPress={() => fetchAppointmentDetails()}
        >
          <RefreshCw color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
          <Text style={styles.retryButtonText}>Try Again</Text>
        </TouchableOpacity>
      </SafeAreaView>
    );
  }

  const rawName =
    appointment?.doctor?.full_name || appointment?.doctor_name || '';
  const docName = getCleanDoctorName(rawName);
  const initials = getDoctorInitials(rawName);
  const specialty =
    appointment?.doctor?.specialty || appointment?.specialty || '';
  const consultationType =
    appointment?.appointment_type || appointment?.type || 'Video';
  const visitFormat =
    appointment?.visit_format ||
    (consultationType.toLowerCase() === 'in_person'
      ? 'In-Person Consultation'
      : 'Video Call');

  const baseFee = appointment?.base_fee_paise
    ? Math.round(appointment.base_fee_paise / 100)
    : Math.round((appointment?.fee || 500) * 0.9);
  const platformFee = appointment?.platform_fee_paise
    ? Math.round(appointment.platform_fee_paise / 100)
    : Math.round((appointment?.fee || 500) * 0.1);
  const totalPaise =
    appointment?.total_payable_paise ||
    (appointment?.base_fee_paise || 0) +
      (appointment?.platform_fee_paise || 0) ||
    (appointment?.fee
      ? appointment.fee > 1000
        ? appointment.fee
        : appointment.fee * 100
      : 50000);
  const totalPaid =
    totalPaise > 1000 ? Math.round(totalPaise / 100) : totalPaise;

  const isActive =
    appointment?.status === 'scheduled' ||
    appointment?.status === 'confirmed' ||
    appointment?.status === 'in_progress' ||
    appointment?.status === 'checked_in';
  const joinEnabled = appointment ? canJoinConsultation(appointment) : false;

  return (
    <SafeAreaView style={styles.screen} edges={['top', 'left', 'right']}>
      {/* Header */}
      <View style={styles.headerRow}>
        <TouchableOpacity
          style={styles.backButton}
          onPress={() => navigation.goBack()}
          accessibilityLabel="Go back"
          accessibilityRole="button"
        >
          <ArrowLeft color="#162623" size={22} />
        </TouchableOpacity>
        <Text style={styles.headerTitle}>Appointment Details</Text>
        <View style={{ width: 40 }} />
      </View>

      <ScrollView
        contentContainerStyle={styles.scrollContent}
        showsVerticalScrollIndicator={false}
      >
        {/* Status Card */}
        <View style={styles.statusCard}>
          <View style={styles.statusHeaderRow}>
            <View style={styles.statusIconBox}>
              {appointment?.status === 'completed' ? (
                <CheckCircle2 color="#0F766E" size={24} />
              ) : appointment?.status === 'cancelled' ? (
                <XCircle color="#D92D20" size={24} />
              ) : (
                <Clock color="#295255" size={24} />
              )}
            </View>
            <View style={{ flex: 1, marginLeft: 12 }}>
              <Text style={styles.statusLabel}>Booking Status</Text>
              <Text style={styles.statusValueText}>
                {appointment?.status
                  ? appointment.status.replace('_', ' ').toUpperCase()
                  : ''}
              </Text>
            </View>
            <View
              style={[
                styles.paymentBadge,
                appointment?.payment_status === 'captured'
                  ? styles.paidBadge
                  : appointment?.payment_status === 'refunded'
                  ? styles.refundedBadge
                  : styles.pendingBadge,
              ]}
            >
              <ShieldCheck
                color={
                  appointment?.payment_status === 'captured'
                    ? '#0F766E'
                    : appointment?.payment_status === 'refunded'
                    ? '#1D4ED8'
                    : '#B45309'
                }
                size={14}
                style={{ marginRight: 4 }}
              />
              <Text
                style={[
                  styles.paymentBadgeText,
                  appointment?.payment_status === 'captured'
                    ? styles.paidBadgeText
                    : appointment?.payment_status === 'refunded'
                    ? styles.refundedBadgeText
                    : styles.pendingBadgeText,
                ]}
              >
                {appointment?.payment_status === 'captured'
                  ? 'Paid'
                  : appointment?.payment_status === 'refunded'
                  ? 'Refunded'
                  : appointment?.status === 'cancelled'
                  ? 'Refund Pending'
                  : 'Pending'}
              </Text>
            </View>
          </View>
        </View>

        {/* Doctor Summary Card */}
        <View style={styles.card}>
          <Text style={styles.cardSectionTitle}>Specialist</Text>
          <View style={styles.doctorRow}>
            {appointment?.doctor_avatar ? (
              <Image
                source={{ uri: appointment.doctor_avatar }}
                style={styles.avatar}
              />
            ) : (
              <View style={styles.avatarPlaceholder}>
                <Text style={styles.avatarInitials}>{initials}</Text>
              </View>
            )}
            <View style={{ flex: 1 }}>
              <Text style={styles.doctorName}>{docName}</Text>
              {specialty ? (
                <Text style={styles.specialtyText}>{specialty}</Text>
              ) : null}
            </View>
          </View>
        </View>

        {/* Visit Information */}
        <View style={styles.card}>
          <Text style={styles.cardSectionTitle}>Visit Information</Text>
          <View style={styles.detailRow}>
            <Text style={styles.detailLabel}>Consultation Type</Text>
            <Text style={styles.detailValue}>{consultationType}</Text>
          </View>
          <View style={styles.detailRow}>
            <Text style={styles.detailLabel}>Visit Format</Text>
            <Text style={styles.detailValue}>{visitFormat}</Text>
          </View>
          <View style={styles.detailRow}>
            <Text style={styles.detailLabel}>Scheduled Date & Time</Text>
            <Text style={styles.dateTimeValue}>
              {appointment ? formatAppointmentDate(appointment.starts_at) : ''}
            </Text>
          </View>
          <View style={styles.detailRow}>
            <Text style={styles.detailLabel}>Consultation Base Fee</Text>
            <Text style={styles.detailValue}>₹{baseFee}</Text>
          </View>
          <View style={styles.detailRow}>
            <Text style={styles.detailLabel}>Platform & Convenience Fee</Text>
            <Text style={styles.detailValue}>₹{platformFee}</Text>
          </View>
          {appointment?.payment_status === 'refunded' && (
            <View style={styles.detailRow}>
              <Text style={styles.detailLabel}>Refund Status & Amount</Text>
              <Text style={[styles.detailValue, { color: '#1D4ED8' }]}>
                Refunded (₹{totalPaid})
              </Text>
            </View>
          )}
          {appointment?.status === 'cancelled' &&
            appointment?.payment_status !== 'refunded' && (
              <View style={styles.detailRow}>
                <Text style={styles.detailLabel}>Refund Status</Text>
                <Text style={[styles.detailValue, { color: '#B45309' }]}>
                  Refund Pending
                </Text>
              </View>
            )}
          <View style={[styles.detailRow, { borderBottomWidth: 0 }]}>
            <Text style={styles.detailLabel}>Total Paid Amount</Text>
            <Text
              style={[
                styles.detailValue,
                { fontFamily: 'Poppins-Bold', color: '#295255' },
              ]}
            >
              ₹{totalPaid}
            </Text>
          </View>
        </View>

        {/* Actions */}
        {isActive && appointment && (
          <View style={styles.actionsContainer}>
            {joinEnabled ? (
              <TouchableOpacity
                style={styles.joinButton}
                onPress={() =>
                  navigation.navigate('VideoConsultation', {
                    appointmentId: appointment.id,
                  })
                }
              >
                <Video color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
                <Text style={styles.joinButtonText}>
                  Join Secure Video Consultation
                </Text>
              </TouchableOpacity>
            ) : (
              <View style={styles.noticeBox}>
                <Clock color="#577877" size={16} style={{ marginRight: 6 }} />
                <Text style={styles.noticeText}>
                  Join button will become active 30 minutes before appointment
                  time.
                </Text>
              </View>
            )}

            <View style={styles.secondaryActionsRow}>
              <TouchableOpacity
                style={styles.rescheduleButton}
                onPress={openRescheduleModal}
              >
                <Calendar
                  color="#295255"
                  size={16}
                  style={{ marginRight: 6 }}
                />
                <Text style={styles.rescheduleButtonText}>Reschedule</Text>
              </TouchableOpacity>

              <TouchableOpacity
                style={styles.cancelButton}
                onPress={() => {
                  setCancelError(null);
                  setCancelModalVisible(true);
                }}
              >
                <XCircle color="#D92D20" size={16} style={{ marginRight: 6 }} />
                <Text style={styles.cancelButtonText}>Cancel Visit</Text>
              </TouchableOpacity>
            </View>
          </View>
        )}
      </ScrollView>

      {/* Custom Cancel Confirmation Modal */}
      <Modal visible={cancelModalVisible} transparent animationType="fade">
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <View style={styles.errorIconBox}>
              <XCircle color="#D92D20" size={48} />
            </View>
            <Text style={styles.modalTitle}>Cancel Appointment</Text>
            <Text style={styles.modalSubtitle}>
              Please provide a reason for cancelling this visit. Your payment
              will be refunded via Razorpay.
            </Text>

            {cancelError ? (
              <Text style={styles.errorBannerText}>{cancelError}</Text>
            ) : null}

            <TextInput
              style={styles.reasonInput}
              placeholder="Cancellation reason"
              placeholderTextColor="#577877"
              value={cancelReason}
              onChangeText={setCancelReason}
            />

            <TouchableOpacity
              style={[
                styles.primaryModalButton,
                { backgroundColor: '#D92D20' },
              ]}
              onPress={handleCancelAppointment}
              disabled={submitting}
            >
              {submitting ? (
                <ActivityIndicator color="#FFFFFF" />
              ) : (
                <Text style={styles.primaryModalButtonText}>
                  Confirm Cancellation
                </Text>
              )}
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.secondaryModalButton}
              onPress={() => setCancelModalVisible(false)}
            >
              <Text style={styles.secondaryModalButtonText}>
                Keep Appointment
              </Text>
            </TouchableOpacity>
          </View>
        </View>
      </Modal>

      {/* Custom Cancel Success Modal */}
      <Modal
        visible={cancelSuccessModalVisible}
        transparent
        animationType="fade"
      >
        <View style={styles.modalBackdrop}>
          <View style={styles.modalCard}>
            <View style={styles.successIconBox}>
              <CheckCircle2 color="#0F766E" size={48} />
            </View>
            <Text style={styles.modalTitle}>Appointment Cancelled</Text>
            <Text style={styles.modalSubtitle}>
              Your appointment has been successfully cancelled and refund has
              been initiated via Razorpay.
            </Text>

            <TouchableOpacity
              style={styles.primaryModalButton}
              onPress={() => {
                setCancelSuccessModalVisible(false);
                fetchAppointmentDetails();
              }}
            >
              <Text style={styles.primaryModalButtonText}>Done</Text>
            </TouchableOpacity>
          </View>
        </View>
      </Modal>

      {/* Custom Reschedule Modal */}
      <Modal visible={rescheduleModalVisible} transparent animationType="fade">
        <View style={styles.modalBackdrop}>
          <View style={[styles.modalCard, { maxWidth: 460, maxHeight: '85%' }]}>
            <View style={styles.successIconBox}>
              <Calendar color="#295255" size={40} />
            </View>
            <Text style={styles.modalTitle}>Reschedule Appointment</Text>
            <Text style={styles.modalSubtitle}>
              Select a new date and available time slot for your consultation
              with {docName}:
            </Text>

            {rescheduleError ? (
              <Text style={styles.errorBannerText}>{rescheduleError}</Text>
            ) : null}

            {availabilityLoading ? (
              <ActivityIndicator
                size="large"
                color="#295255"
                style={{ marginVertical: 30 }}
              />
            ) : uniqueDates.length > 0 ? (
              <ScrollView
                style={{ width: '100%', maxHeight: 280 }}
                showsVerticalScrollIndicator={false}
              >
                <Text style={styles.sectionHeaderLabel}>Available Dates</Text>
                <ScrollView
                  horizontal
                  showsHorizontalScrollIndicator={false}
                  style={{ marginBottom: 16 }}
                >
                  <View style={{ flexDirection: 'row', gap: 8 }}>
                    {uniqueDates.map(dStr => {
                      const isSelected = selectedDate === dStr;
                      return (
                        <TouchableOpacity
                          key={dStr}
                          style={[
                            styles.dateChip,
                            isSelected && styles.selectedDateChip,
                          ]}
                          onPress={() => {
                            setSelectedDate(dStr);
                            setSelectedSlot(null);
                          }}
                        >
                          <Text
                            style={[
                              styles.dateChipText,
                              isSelected && styles.selectedDateChipText,
                            ]}
                          >
                            {formatDateTab(dStr)}
                          </Text>
                        </TouchableOpacity>
                      );
                    })}
                  </View>
                </ScrollView>

                <Text style={styles.sectionHeaderLabel}>
                  Available Time Slots
                </Text>
                <View style={styles.slotsGrid}>
                  {slotsForSelectedDate.map(slot => {
                    const slotTime = slot.starts_at || slot;
                    const isSelected = selectedSlot === slot;
                    const timeLabel = formatSlotTime(slotTime);
                    return (
                      <TouchableOpacity
                        key={slot.id || slotTime}
                        style={[
                          styles.slotChip,
                          isSelected && styles.selectedSlotChip,
                        ]}
                        onPress={() => setSelectedSlot(slot)}
                      >
                        <Clock
                          color={isSelected ? '#FFFFFF' : '#295255'}
                          size={14}
                          style={{ marginRight: 6 }}
                        />
                        <Text
                          style={[
                            styles.slotChipText,
                            isSelected && styles.selectedSlotChipText,
                          ]}
                        >
                          {timeLabel}
                        </Text>
                      </TouchableOpacity>
                    );
                  })}
                </View>
              </ScrollView>
            ) : (
              <View style={styles.emptySlotsContainer}>
                <Calendar
                  color="#94A3B8"
                  size={36}
                  style={{ marginBottom: 8 }}
                />
                <Text style={styles.emptySlotsText}>
                  No open time slots currently available for this specialist.
                </Text>
              </View>
            )}

            <TouchableOpacity
              style={[
                styles.primaryModalButton,
                (!selectedSlot || submitting) && styles.disabledModalButton,
              ]}
              onPress={handleRescheduleAppointment}
              disabled={!selectedSlot || submitting}
            >
              {submitting ? (
                <ActivityIndicator color="#FFFFFF" />
              ) : (
                <Text style={styles.primaryModalButtonText}>
                  Confirm Reschedule
                </Text>
              )}
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.secondaryModalButton}
              onPress={() => setRescheduleModalVisible(false)}
            >
              <Text style={styles.secondaryModalButtonText}>Close</Text>
            </TouchableOpacity>
          </View>
        </View>
      </Modal>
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
  headerRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 20,
    paddingVertical: 12,
    backgroundColor: '#FFFFFF',
    borderBottomWidth: 1,
    borderBottomColor: '#E2E8F0',
  },
  backButton: {
    width: 40,
    height: 40,
    borderRadius: 12,
    backgroundColor: '#F0F5F7',
    justifyContent: 'center',
    alignItems: 'center',
  },
  headerTitle: { fontFamily: 'Poppins-Bold', fontSize: 18, color: '#162623' },
  scrollContent: { padding: 20, paddingBottom: 100 },
  statusCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 20,
    padding: 18,
    marginBottom: 16,
    borderWidth: 1,
    borderColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.03,
    shadowRadius: 3,
    elevation: 1,
  },
  statusHeaderRow: { flexDirection: 'row', alignItems: 'center' },
  statusIconBox: {
    width: 44,
    height: 44,
    borderRadius: 14,
    backgroundColor: '#EBF4F4',
    justifyContent: 'center',
    alignItems: 'center',
  },
  statusLabel: {
    fontFamily: 'Poppins-Regular',
    fontSize: 11,
    color: '#577877',
    textTransform: 'uppercase',
  },
  statusValueText: {
    fontFamily: 'Poppins-Bold',
    fontSize: 15,
    color: '#162623',
  },
  paymentBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 10,
  },
  paidBadge: { backgroundColor: '#EBF9F5' },
  pendingBadge: { backgroundColor: '#FEF3C7' },
  refundedBadge: { backgroundColor: '#EFF6FF' },
  paymentBadgeText: { fontFamily: 'Poppins-SemiBold', fontSize: 11 },
  paidBadgeText: { color: '#065F46' },
  pendingBadgeText: { color: '#92400E' },
  refundedBadgeText: { color: '#1D4ED8' },
  card: {
    backgroundColor: '#FFFFFF',
    borderRadius: 20,
    padding: 20,
    marginBottom: 16,
    borderWidth: 1,
    borderColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.03,
    shadowRadius: 3,
    elevation: 1,
  },
  cardSectionTitle: {
    fontFamily: 'Poppins-Bold',
    fontSize: 15,
    color: '#162623',
    marginBottom: 14,
  },
  doctorRow: { flexDirection: 'row', alignItems: 'center' },
  avatar: {
    width: 56,
    height: 56,
    borderRadius: 28,
    backgroundColor: '#EBF4F4',
    marginRight: 14,
  },
  avatarPlaceholder: {
    width: 56,
    height: 56,
    borderRadius: 28,
    backgroundColor: '#295255',
    justifyContent: 'center',
    alignItems: 'center',
    marginRight: 14,
  },
  avatarInitials: {
    fontFamily: 'Poppins-Bold',
    fontSize: 20,
    color: '#FFFFFF',
  },
  doctorName: {
    fontFamily: 'Poppins-Bold',
    fontSize: 16,
    color: '#162623',
    marginBottom: 2,
  },
  specialtyText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 13,
    color: '#295255',
  },
  detailRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingVertical: 10,
    borderBottomWidth: 1,
    borderBottomColor: '#F0F5F7',
  },
  detailLabel: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
  },
  detailValue: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 13,
    color: '#162623',
  },
  dateTimeValue: { fontFamily: 'Poppins-Bold', fontSize: 13, color: '#295255' },
  actionsContainer: { marginTop: 8, gap: 12 },
  joinButton: {
    backgroundColor: '#295255',
    borderRadius: 16,
    paddingVertical: 16,
    flexDirection: 'row',
    justifyContent: 'center',
    alignItems: 'center',
    shadowColor: '#295255',
    shadowOffset: { width: 0, height: 3 },
    shadowOpacity: 0.15,
    shadowRadius: 4,
    elevation: 2,
  },
  joinButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 15,
    color: '#FFFFFF',
  },
  noticeBox: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#F0F5F7',
    borderRadius: 14,
    padding: 14,
    borderWidth: 1,
    borderColor: '#E2E8F0',
  },
  noticeText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 12,
    color: '#577877',
    flex: 1,
    marginLeft: 4,
  },
  secondaryActionsRow: { flexDirection: 'row', gap: 12 },
  rescheduleButton: {
    flex: 1,
    backgroundColor: '#EBF4F4',
    borderWidth: 1,
    borderColor: '#C2DADB',
    borderRadius: 14,
    paddingVertical: 14,
    flexDirection: 'row',
    justifyContent: 'center',
    alignItems: 'center',
  },
  rescheduleButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#295255',
  },
  cancelButton: {
    flex: 1,
    backgroundColor: '#FEF2F2',
    borderWidth: 1,
    borderColor: '#FEE2E2',
    borderRadius: 14,
    paddingVertical: 14,
    flexDirection: 'row',
    justifyContent: 'center',
    alignItems: 'center',
  },
  cancelButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#D92D20',
  },
  modalBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(0, 0, 0, 0.5)',
    justifyContent: 'center',
    alignItems: 'center',
    padding: 20,
  },
  modalCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 24,
    padding: 24,
    width: '100%',
    maxWidth: 400,
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 4 },
    shadowOpacity: 0.1,
    shadowRadius: 8,
    elevation: 5,
  },
  successIconBox: {
    width: 80,
    height: 80,
    borderRadius: 40,
    backgroundColor: '#EBF4F4',
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: 16,
  },
  errorIconBox: {
    width: 80,
    height: 80,
    borderRadius: 40,
    backgroundColor: '#FEF2F2',
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: 16,
  },
  modalTitle: {
    fontFamily: 'Poppins-Bold',
    fontSize: 20,
    color: '#162623',
    marginBottom: 6,
    textAlign: 'center',
  },
  modalSubtitle: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
    textAlign: 'center',
    marginBottom: 20,
    lineHeight: 18,
  },
  reasonInput: {
    width: '100%',
    backgroundColor: '#F0F5F7',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    borderRadius: 14,
    paddingHorizontal: 14,
    paddingVertical: 12,
    fontFamily: 'Poppins-Regular',
    fontSize: 14,
    color: '#162623',
    marginBottom: 20,
  },
  primaryModalButton: {
    width: '100%',
    backgroundColor: '#295255',
    borderRadius: 16,
    paddingVertical: 14,
    flexDirection: 'row',
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: 10,
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 2 },
    shadowOpacity: 0.15,
    shadowRadius: 3,
    elevation: 2,
  },
  primaryModalButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#FFFFFF',
  },
  secondaryModalButton: {
    width: '100%',
    backgroundColor: '#F0F5F7',
    borderRadius: 16,
    paddingVertical: 14,
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#E2E8F0',
  },
  secondaryModalButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#577877',
  },
  dateChip: {
    backgroundColor: '#F0F5F7',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 12,
  },
  selectedDateChip: { backgroundColor: '#295255', borderColor: '#295255' },
  dateChipText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 13,
    color: '#577877',
  },
  selectedDateChipText: { color: '#FFFFFF' },
  slotsGrid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
    marginBottom: 16,
  },
  slotChip: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#F0F5F7',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    paddingHorizontal: 12,
    paddingVertical: 10,
    borderRadius: 12,
    width: '48%',
  },
  selectedSlotChip: { backgroundColor: '#295255', borderColor: '#295255' },
  slotChipText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 13,
    color: '#295255',
  },
  selectedSlotChipText: { color: '#FFFFFF' },
  disabledModalButton: { backgroundColor: '#CBD5E1' },
  sectionHeaderLabel: {
    fontFamily: 'Poppins-Bold',
    fontSize: 13,
    color: '#162623',
    marginBottom: 8,
    alignSelf: 'flex-start',
  },
  errorBannerText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#D92D20',
    marginBottom: 12,
    textAlign: 'center',
  },
  emptySlotsContainer: {
    alignItems: 'center',
    paddingVertical: 24,
    width: '100%',
  },
  emptySlotsText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
    textAlign: 'center',
  },
});