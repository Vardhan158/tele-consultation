import React, { useEffect, useState, useCallback } from 'react';
import {
  View,
  Text,
  ScrollView,
  TouchableOpacity,
  StyleSheet,
  ActivityIndicator,
  Alert,
  Image,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  ArrowLeft,
  Star,
  Award,
  Languages,
  Calendar,
  Clock,
  CheckCircle,
  AlertCircle,
  RefreshCw,
  Building2,
} from 'lucide-react-native';
import { apiClient } from '../../../api/client';
import { Doctor } from '../../../types';
import {
  getCleanDoctorName,
  getNameWithoutDr,
  getDoctorInitials,
  normalizeLanguage,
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

export default function DoctorProfileScreen({ route, navigation }: any) {
  const { doctorId } = route.params || {};
  const [doctor, setDoctor] = useState<Doctor | null>(
    route.params?.doctor || null,
  );
  const [availability, setAvailability] = useState<any[]>([]);
  const [selectedSlot, setSelectedSlot] = useState<string | null>(null);

  // Dynamic booking options from backend
  const [appointmentTypes, setAppointmentTypes] = useState<string[]>([]);
  const [selectedAppointmentType, setSelectedAppointmentType] =
    useState<string>('');
  const [visitFormats, setVisitFormats] = useState<string[]>([]);
  const [selectedVisitFormat, setSelectedVisitFormat] = useState<string>('');
  const [pricing, setPricing] = useState<any>(null);

  const [loading, setLoading] = useState(!doctor);
  const [availabilityLoading, setAvailabilityLoading] = useState(true);
  const [optionsLoading, setOptionsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const fetchDoctorDetails = useCallback(async () => {
    try {
      setLoading(true);
      setError(null);
      const res = await apiClient.get('/api/v1/patient/doctors');
      const allDoctors: Doctor[] = res.data || [];
      const found = allDoctors.find(d => d.id === doctorId);
      if (found) {
        setDoctor(found);
      } else {
        setError('Doctor profile not found.');
      }
    } catch (err: any) {
      setError(err?.message || 'Failed to load doctor profile.');
    } finally {
      setLoading(false);
    }
  }, [doctorId]);

  const fetchBookingOptions = useCallback(async () => {
    try {
      setOptionsLoading(true);
      let res;
      try {
        res = await apiClient.get('/api/v1/patient/booking-options');
      } catch {
        res = await apiClient.get('/patient/booking-options');
      }
      const types = res.data?.appointment_types || [];
      const formats = res.data?.visit_formats || [];
      setAppointmentTypes(types);
      setVisitFormats(formats);
      if (types.length > 0) setSelectedAppointmentType(types[0]);
      if (formats.length > 0) setSelectedVisitFormat(formats[0]);
    } catch (err) {
      console.error('Error fetching booking options', err);
      setAppointmentTypes(['Video', 'In-person']);
      setSelectedAppointmentType('Video');
      setVisitFormats(['Video Call', 'Clinic Visit']);
      setSelectedVisitFormat('Video Call');
    } finally {
      setOptionsLoading(false);
    }
  }, []);

  const fetchPricing = useCallback(
    async (aptType: string) => {
      if (!doctorId || !aptType) return;
      try {
        let res;
        try {
          res = await apiClient.get(
            `/api/v1/patient/doctors/${doctorId}/pricing`,
            {
              params: { appointment_type: aptType },
            },
          );
        } catch {
          res = await apiClient.get(`/patient/doctors/${doctorId}/pricing`, {
            params: { appointment_type: aptType },
          });
        }
        setPricing(res.data);
      } catch (err) {
        console.error('Error fetching pricing', err);
      }
    },
    [doctorId],
  );

  const fetchAvailability = useCallback(async () => {
    if (!doctorId) return;
    try {
      setAvailabilityLoading(true);
      let res;
      try {
        res = await apiClient.get(
          `/api/v1/patient/doctors/${doctorId}/availability`,
        );
      } catch {
        res = await apiClient.get(`/patient/doctors/${doctorId}/availability`);
      }
      const slots = res.data || [];
      const now = Date.now();
      const validSlots = slots.filter((slot: any) => {
        const slotTime = slot.starts_at || slot;
        return new Date(slotTime).getTime() > now;
      });
      setAvailability(validSlots);
    } catch (err) {
      console.error('Error fetching availability', err);
      setAvailability([]);
    } finally {
      setAvailabilityLoading(false);
    }
  }, [doctorId]);

  useEffect(() => {
    if (!doctor && doctorId) {
      fetchDoctorDetails();
    }
    if (doctorId) {
      fetchBookingOptions();
      fetchAvailability();
    }
  }, [
    doctor,
    doctorId,
    fetchDoctorDetails,
    fetchBookingOptions,
    fetchAvailability,
  ]);

  useEffect(() => {
    if (selectedAppointmentType) {
      fetchPricing(selectedAppointmentType);
    }
  }, [selectedAppointmentType, fetchPricing]);

  const handleBookAppointment = () => {
    if (!selectedSlot || !doctor) {
      Alert.alert(
        'Selection Required',
        'Please select an available time slot for your consultation.',
      );
      return;
    }
    if (!selectedAppointmentType || !selectedVisitFormat) {
      Alert.alert(
        'Configuration Required',
        'Please select a valid appointment type and visit format.',
      );
      return;
    }

    navigation.navigate('AppointmentReview', {
      doctorId: doctor.id,
      doctor,
      selectedSlot,
      appointmentType: selectedAppointmentType,
      visitFormat: selectedVisitFormat,
    });
  };

  if (loading) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <ActivityIndicator size="large" color="#295255" />
        <Text style={styles.loadingText}>Loading doctor profile...</Text>
      </SafeAreaView>
    );
  }

  if (error || !doctor) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <AlertCircle color="#D92D20" size={48} />
        <Text style={styles.errorTitle}>Profile Unavailable</Text>
        <Text style={styles.errorText}>
          {error || 'Doctor information could not be loaded.'}
        </Text>
        <TouchableOpacity
          style={styles.retryButton}
          onPress={() => fetchDoctorDetails()}
        >
          <RefreshCw color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
          <Text style={styles.retryButtonText}>Try Again</Text>
        </TouchableOpacity>
      </SafeAreaView>
    );
  }

  const rawName = doctor.full_name || doctor.name || 'Specialist';
  const docName = getCleanDoctorName(rawName);
  const nameWithoutDr = getNameWithoutDr(rawName);
  const initials = getDoctorInitials(rawName);

  const effectiveFeePaise =
    pricing?.total_payable_paise ||
    doctor.total_payable_paise ||
    doctor.fee_paise;
  const fee = effectiveFeePaise
    ? Math.round(effectiveFeePaise / 100)
    : doctor.consultation_fee;

  const langs = (doctor.supported_languages || doctor.languages || []).map(
    normalizeLanguage,
  );
  const clinic = doctor.clinic_name || doctor.hospital_affiliation;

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
        <Text style={styles.headerTitle}>Doctor Profile</Text>
        <View style={{ width: 40 }} />
      </View>

      <ScrollView
        contentContainerStyle={styles.scrollContent}
        showsVerticalScrollIndicator={false}
      >
        {/* Doctor Info Card */}
        <View style={styles.profileCard}>
          <View style={styles.profileHeader}>
            {doctor.avatar_url ? (
              <Image
                source={{ uri: doctor.avatar_url }}
                style={styles.avatar}
              />
            ) : (
              <View style={styles.avatarPlaceholder}>
                <Text style={styles.avatarInitials}>{initials}</Text>
              </View>
            )}
            <View style={styles.profileInfo}>
              <View style={styles.nameRow}>
                <Text style={styles.doctorName} numberOfLines={1}>
                  {docName}
                </Text>
                <CheckCircle
                  color="#0F766E"
                  size={18}
                  style={{ marginLeft: 6 }}
                />
              </View>
              <Text style={styles.specialtyText}>{doctor.specialty}</Text>
              {doctor.qualification && (
                <Text style={styles.qualificationText}>
                  {doctor.qualification}
                </Text>
              )}
            </View>
          </View>

          {/* Quick Metrics */}
          <View style={styles.metricsRow}>
            {doctor.rating !== undefined && doctor.rating !== null && (
              <>
                <View style={styles.metricItem}>
                  <Star color="#F59E0B" size={18} style={{ marginRight: 4 }} />
                  <Text style={styles.metricValue}>{doctor.rating}</Text>
                  <Text style={styles.metricLabel}>Rating</Text>
                </View>
                <View style={styles.metricDivider} />
              </>
            )}
            {doctor.experience_years !== undefined &&
              doctor.experience_years !== null && (
                <>
                  <View style={styles.metricItem}>
                    <Award
                      color="#295255"
                      size={18}
                      style={{ marginRight: 4 }}
                    />
                    <Text style={styles.metricValue}>
                      {doctor.experience_years} yrs
                    </Text>
                    <Text style={styles.metricLabel}>Experience</Text>
                  </View>
                  <View style={styles.metricDivider} />
                </>
              )}
            {fee !== undefined && fee !== null && (
              <View style={styles.metricItem}>
                <Text style={styles.feeCurrency}>₹</Text>
                <Text style={styles.metricValue}>{fee}</Text>
                <Text style={styles.metricLabel}>Fee</Text>
              </View>
            )}
          </View>
        </View>

        {/* Dynamic Appointment Type & Visit Format Selectors */}
        <View style={styles.card}>
          <Text style={styles.cardTitle}>Consultation Options</Text>
          {optionsLoading ? (
            <ActivityIndicator
              size="small"
              color="#295255"
              style={{ marginVertical: 10 }}
            />
          ) : (
            <>
              <Text style={styles.subLabel}>Appointment Type</Text>
              <View style={styles.chipRow}>
                {appointmentTypes.map(type => {
                  const isSelected = selectedAppointmentType === type;
                  return (
                    <TouchableOpacity
                      key={type}
                      style={[
                        styles.optionChip,
                        isSelected && styles.selectedOptionChip,
                      ]}
                      onPress={() => setSelectedAppointmentType(type)}
                    >
                      <Text
                        style={[
                          styles.optionChipText,
                          isSelected && styles.selectedOptionChipText,
                        ]}
                      >
                        {type}
                      </Text>
                    </TouchableOpacity>
                  );
                })}
              </View>

              <Text style={[styles.subLabel, { marginTop: 14 }]}>
                Visit Format
              </Text>
              <View style={styles.chipRow}>
                {visitFormats.map(format => {
                  const isSelected = selectedVisitFormat === format;
                  return (
                    <TouchableOpacity
                      key={format}
                      style={[
                        styles.optionChip,
                        isSelected && styles.selectedOptionChip,
                      ]}
                      onPress={() => setSelectedVisitFormat(format)}
                    >
                      <Text
                        style={[
                          styles.optionChipText,
                          isSelected && styles.selectedOptionChipText,
                        ]}
                      >
                        {format}
                      </Text>
                    </TouchableOpacity>
                  );
                })}
              </View>
            </>
          )}
        </View>

        {/* About & Affiliation */}
        <View style={styles.card}>
          <Text style={styles.cardTitle}>About Doctor</Text>
          <Text style={styles.bioText}>
            {doctor.bio ||
              `Dr. ${nameWithoutDr} is a verified ${
                doctor.specialty
              } specialist${
                doctor.qualification ? ` holding ${doctor.qualification}` : ''
              }${
                doctor.experience_years
                  ? ` with ${doctor.experience_years} years of professional experience`
                  : ''
              }.`}
          </Text>

          {clinic && (
            <View style={styles.affiliationRow}>
              <Building2 color="#577877" size={18} style={{ marginRight: 8 }} />
              <Text style={styles.affiliationText}>{clinic}</Text>
            </View>
          )}

          {langs.length > 0 && (
            <View style={styles.languagesRow}>
              <Languages color="#577877" size={18} style={{ marginRight: 8 }} />
              <Text style={styles.languagesText}>
                Languages: {langs.join(', ')}
              </Text>
            </View>
          )}
        </View>

        {/* Availability & Booking Slots */}
        <View style={styles.card}>
          <Text style={styles.cardTitle}>Select Consultation Slot</Text>
          {availabilityLoading ? (
            <ActivityIndicator
              size="small"
              color="#295255"
              style={{ marginVertical: 20 }}
            />
          ) : availability.length > 0 ? (
            <View style={styles.slotsGrid}>
              {availability.map(slot => {
                const slotTime = slot.starts_at || slot;
                const isSelected = selectedSlot === slotTime;
                const formattedDate = formatAppointmentDate(slotTime);
                return (
                  <TouchableOpacity
                    key={slot.id || slotTime}
                    style={[
                      styles.slotChip,
                      isSelected && styles.selectedSlotChip,
                    ]}
                    onPress={() => setSelectedSlot(slotTime)}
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
                      {formattedDate}
                    </Text>
                  </TouchableOpacity>
                );
              })}
            </View>
          ) : (
            <View style={styles.emptySlotsContainer}>
              <Calendar color="#94A3B8" size={32} style={{ marginBottom: 8 }} />
              <Text style={styles.emptySlotsText}>
                No open time slots currently listed.
              </Text>
            </View>
          )}
        </View>

        {/* Action Button */}
        <TouchableOpacity
          style={[
            styles.bookButton,
            !selectedSlot && styles.disabledBookButton,
          ]}
          onPress={handleBookAppointment}
          disabled={!selectedSlot}
        >
          <Calendar color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
          <Text style={styles.bookButtonText}>
            {selectedSlot
              ? 'Review & Proceed to Payment'
              : 'Select a Slot to Continue'}
          </Text>
        </TouchableOpacity>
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
  profileCard: {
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
  profileHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    marginBottom: 20,
  },
  avatar: {
    width: 72,
    height: 72,
    borderRadius: 36,
    backgroundColor: '#EBF4F4',
    marginRight: 16,
  },
  avatarPlaceholder: {
    width: 72,
    height: 72,
    borderRadius: 36,
    backgroundColor: '#295255',
    justifyContent: 'center',
    alignItems: 'center',
    marginRight: 16,
  },
  avatarInitials: {
    fontFamily: 'Poppins-Bold',
    fontSize: 28,
    color: '#FFFFFF',
  },
  profileInfo: { flex: 1 },
  nameRow: { flexDirection: 'row', alignItems: 'center', marginBottom: 2 },
  doctorName: { fontFamily: 'Poppins-Bold', fontSize: 18, color: '#162623' },
  specialtyText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#295255',
    marginBottom: 2,
  },
  qualificationText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 12,
    color: '#577877',
  },
  metricsRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    backgroundColor: '#F0F5F7',
    borderRadius: 16,
    padding: 14,
    borderWidth: 1,
    borderColor: '#E2E8F0',
  },
  metricItem: {
    flex: 1,
    alignItems: 'center',
    flexDirection: 'row',
    justifyContent: 'center',
  },
  metricValue: {
    fontFamily: 'Poppins-Bold',
    fontSize: 15,
    color: '#162623',
    marginLeft: 2,
  },
  metricLabel: {
    fontFamily: 'Poppins-Regular',
    fontSize: 11,
    color: '#577877',
    marginLeft: 4,
  },
  feeCurrency: { fontFamily: 'Poppins-Bold', fontSize: 14, color: '#162623' },
  metricDivider: {
    width: 1,
    height: 24,
    backgroundColor: '#E2E8F0',
    marginHorizontal: 8,
  },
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
  cardTitle: {
    fontFamily: 'Poppins-Bold',
    fontSize: 16,
    color: '#162623',
    marginBottom: 12,
  },
  subLabel: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 13,
    color: '#162623',
    marginBottom: 8,
  },
  chipRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  optionChip: {
    backgroundColor: '#F0F5F7',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 14,
  },
  selectedOptionChip: { backgroundColor: '#295255', borderColor: '#295255' },
  optionChipText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 13,
    color: '#577877',
  },
  selectedOptionChipText: { color: '#FFFFFF' },
  bioText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
    lineHeight: 20,
    marginBottom: 12,
  },
  affiliationRow: { flexDirection: 'row', alignItems: 'center', marginTop: 8 },
  affiliationText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 13,
    color: '#162623',
  },
  languagesRow: { flexDirection: 'row', alignItems: 'center', marginTop: 8 },
  languagesText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 13,
    color: '#162623',
  },
  slotsGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  slotChip: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#EBF4F4',
    borderWidth: 1,
    borderColor: '#C2DADB',
    paddingHorizontal: 12,
    paddingVertical: 10,
    borderRadius: 12,
    marginBottom: 8,
  },
  selectedSlotChip: { backgroundColor: '#295255', borderColor: '#295255' },
  slotChipText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 12,
    color: '#295255',
  },
  selectedSlotChipText: { color: '#FFFFFF' },
  emptySlotsContainer: { alignItems: 'center', paddingVertical: 16 },
  emptySlotsText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
  },
  bookButton: {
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
    marginTop: 8,
  },
  disabledBookButton: { backgroundColor: '#94A3B8', opacity: 0.7 },
  bookButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 15,
    color: '#FFFFFF',
  },
});
