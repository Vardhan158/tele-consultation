import React, { useEffect, useState, useCallback, useMemo } from 'react';
import {
  View,
  Text,
  FlatList,
  TextInput,
  TouchableOpacity,
  StyleSheet,
  ActivityIndicator,
  RefreshControl,
  Image,
  Modal,
  ScrollView,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  Search,
  Stethoscope,
  Star,
  Award,
  ChevronRight,
  CheckCircle,
  AlertCircle,
  RefreshCw,
  Filter,
  X,
  Languages,
} from 'lucide-react-native';
import { apiClient } from '../../../api/client';
import { Doctor } from '../../../types';
import {
  getCleanDoctorName,
  getDoctorInitials,
  normalizeLanguage,
} from '../../../utils/doctorFormatting';

export default function FindDoctorsScreen({ navigation }: any) {
  const [doctors, setDoctors] = useState<Doctor[]>([]);
  const [search, setSearch] = useState('');
  const [selectedSpecialty, setSelectedSpecialty] = useState('All');
  const [selectedLanguage, setSelectedLanguage] = useState('All');
  const [filterModal, setFilterModal] = useState(false);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchDoctors = useCallback(async (isRefresh = false) => {
    try {
      if (isRefresh) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError(null);
      const res = await apiClient.get('/api/v1/patient/doctors');
      const list: Doctor[] = res.data || [];
      setDoctors(list);
    } catch (err: any) {
      setError(err?.message || 'Failed to load doctors directory.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    fetchDoctors();
  }, [fetchDoctors]);

  // Dynamically derive specialty and normalized language filters from backend data
  const dynamicSpecialties = useMemo(() => {
    const specs = new Set<string>();
    doctors.forEach(d => {
      if (d.specialty) specs.add(d.specialty);
    });
    return ['All', ...Array.from(specs)];
  }, [doctors]);

  const dynamicLanguages = useMemo(() => {
    const langs = new Set<string>();
    doctors.forEach(d => {
      const langsList = d.supported_languages || d.languages || [];
      langsList.forEach(l => {
        if (l) langs.add(normalizeLanguage(l));
      });
    });
    return ['All', ...Array.from(langs)];
  }, [doctors]);

  // Filtered doctors
  const filteredDoctors = useMemo(() => {
    return doctors.filter(doc => {
      const name = doc.full_name || doc.name || '';
      const specialty = doc.specialty || '';
      const clinic = doc.clinic_name || '';
      const qualification = doc.qualification || '';
      const docLangs = (doc.supported_languages || doc.languages || []).map(
        normalizeLanguage,
      );

      // Search filter
      const matchesSearch =
        !search.trim() ||
        name.toLowerCase().includes(search.toLowerCase()) ||
        specialty.toLowerCase().includes(search.toLowerCase()) ||
        clinic.toLowerCase().includes(search.toLowerCase()) ||
        qualification.toLowerCase().includes(search.toLowerCase());

      // Specialty filter
      const matchesSpecialty =
        selectedSpecialty === 'All' ||
        specialty.toLowerCase() === selectedSpecialty.toLowerCase();

      // Language filter
      const matchesLanguage =
        selectedLanguage === 'All' ||
        docLangs.some(l => l.toLowerCase() === selectedLanguage.toLowerCase());

      return matchesSearch && matchesSpecialty && matchesLanguage;
    });
  }, [doctors, search, selectedSpecialty, selectedLanguage]);

  if (loading && !refreshing) {
    return (
      <SafeAreaView
        style={styles.centerContainer}
        edges={['top', 'left', 'right']}
      >
        <ActivityIndicator size="large" color="#295255" />
        <Text style={styles.loadingText}>Loading specialists directory...</Text>
      </SafeAreaView>
    );
  }

  if (error && !doctors.length) {
    return (
      <SafeAreaView
        style={styles.centerContainer}
        edges={['top', 'left', 'right']}
      >
        <AlertCircle color="#D92D20" size={48} />
        <Text style={styles.errorTitle}>Connection Error</Text>
        <Text style={styles.errorText}>{error}</Text>
        <TouchableOpacity
          style={styles.retryButton}
          onPress={() => fetchDoctors()}
        >
          <RefreshCw color="#FFFFFF" size={18} style={{ marginRight: 8 }} />
          <Text style={styles.retryButtonText}>Try Again</Text>
        </TouchableOpacity>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.screen} edges={['top', 'left', 'right']}>
      {/* Header & Search */}
      <View style={styles.headerContainer}>
        <View style={styles.headerRow}>
          <View>
            <Text style={styles.headerTitle}>Find Specialists</Text>
            <Text style={styles.headerSubtitle}>
              Connect with verified clinical experts
            </Text>
          </View>
          <TouchableOpacity
            style={styles.filterIconButton}
            onPress={() => setFilterModal(true)}
            accessibilityLabel="Open filters"
            accessibilityRole="button"
          >
            <Filter color="#295255" size={20} />
          </TouchableOpacity>
        </View>

        <View style={styles.searchBox}>
          <Search color="#577877" size={20} style={styles.searchIcon} />
          <TextInput
            style={styles.searchInput}
            placeholder="Search doctors or specialties"
            placeholderTextColor="#577877"
            value={search}
            onChangeText={setSearch}
          />
        </View>

        {/* Dynamic Specialty Filter Pills */}
        <FlatList
          horizontal
          data={dynamicSpecialties}
          keyExtractor={item => item}
          showsHorizontalScrollIndicator={false}
          contentContainerStyle={styles.filterList}
          renderItem={({ item }) => {
            const isSelected = selectedSpecialty === item;
            return (
              <TouchableOpacity
                style={[
                  styles.filterChip,
                  isSelected && styles.selectedFilterChip,
                ]}
                onPress={() => setSelectedSpecialty(item)}
              >
                <Text
                  style={[
                    styles.filterChipText,
                    isSelected && styles.selectedFilterChipText,
                  ]}
                >
                  {item}
                </Text>
              </TouchableOpacity>
            );
          }}
        />
      </View>

      {/* Doctor List */}
      <FlatList
        data={filteredDoctors}
        keyExtractor={item => item.id}
        contentContainerStyle={styles.listContent}
        showsVerticalScrollIndicator={false}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => fetchDoctors(true)}
            tintColor="#295255"
          />
        }
        ListEmptyComponent={
          <View style={styles.emptyContainer}>
            <Stethoscope
              color="#94A3B8"
              size={48}
              style={{ marginBottom: 12 }}
            />
            <Text style={styles.emptyTitle}>No specialists found</Text>
            <Text style={styles.emptySubtitle}>
              Try adjusting your search query or specialty filter.
            </Text>
          </View>
        }
        renderItem={({ item }) => {
          const rawName = item.full_name || item.name || 'Specialist';
          const docName = getCleanDoctorName(rawName);
          const initials = getDoctorInitials(rawName);
          const feeRaw = item.total_payable_paise || item.fee_paise;
          const fee = feeRaw ? Math.round(feeRaw / 100) : item.consultation_fee;
          const langs = (item.supported_languages || item.languages || []).map(
            normalizeLanguage,
          );

          return (
            <TouchableOpacity
              style={styles.doctorCard}
              onPress={() =>
                navigation.navigate('DoctorProfile', {
                  doctorId: item.id,
                  doctor: item,
                })
              }
            >
              <View style={styles.doctorCardContent}>
                {item.avatar_url ? (
                  <Image
                    source={{ uri: item.avatar_url }}
                    style={styles.doctorAvatar}
                  />
                ) : (
                  <View style={styles.doctorAvatarPlaceholder}>
                    <Text style={styles.doctorAvatarInitials}>{initials}</Text>
                  </View>
                )}

                <View style={styles.doctorDetails}>
                  <View style={styles.nameRow}>
                    <Text style={styles.doctorName} numberOfLines={1}>
                      {docName}
                    </Text>
                    <CheckCircle
                      color="#0F766E"
                      size={16}
                      style={{ marginLeft: 4 }}
                    />
                  </View>

                  <Text style={styles.doctorSpecialty} numberOfLines={1}>
                    {item.specialty}
                  </Text>

                  {item.qualification && (
                    <Text style={styles.qualificationText} numberOfLines={1}>
                      {item.qualification}
                    </Text>
                  )}

                  <View style={styles.metaRow}>
                    {item.rating !== undefined && item.rating !== null && (
                      <>
                        <View style={styles.metaItem}>
                          <Star
                            color="#F59E0B"
                            size={14}
                            style={{ marginRight: 3 }}
                          />
                          <Text style={styles.metaText}>{item.rating}</Text>
                        </View>
                        <View style={styles.metaDot} />
                      </>
                    )}
                    {item.experience_years !== undefined &&
                      item.experience_years !== null && (
                        <View style={styles.metaItem}>
                          <Award
                            color="#295255"
                            size={14}
                            style={{ marginRight: 3 }}
                          />
                          <Text style={styles.metaText}>
                            {item.experience_years} yrs exp
                          </Text>
                        </View>
                      )}
                  </View>

                  {langs.length > 0 && (
                    <Text style={styles.languagesText} numberOfLines={1}>
                      Speaks: {langs.join(', ')}
                    </Text>
                  )}
                </View>

                <View style={styles.feeContainer}>
                  {fee !== undefined && fee !== null ? (
                    <Text style={styles.feeAmount}>₹{fee}</Text>
                  ) : null}
                  <View style={styles.arrowButtonBox}>
                    <ChevronRight color="#295255" size={18} />
                  </View>
                </View>
              </View>
            </TouchableOpacity>
          );
        }}
      />

      {/* Filter Modal */}
      <Modal visible={filterModal} animationType="slide" transparent>
        <View style={styles.modalOverlay}>
          <View style={styles.modalContent}>
            <View style={styles.modalHeader}>
              <Text style={styles.modalTitle}>Filter Specialists</Text>
              <TouchableOpacity onPress={() => setFilterModal(false)}>
                <X color="#162623" size={24} />
              </TouchableOpacity>
            </View>

            <ScrollView
              contentContainerStyle={styles.modalScroll}
              showsVerticalScrollIndicator={false}
            >
              <Text style={styles.modalSectionTitle}>Specialty</Text>
              <View style={styles.modalChipsGrid}>
                {dynamicSpecialties.map(spec => (
                  <TouchableOpacity
                    key={spec}
                    style={[
                      styles.modalChip,
                      selectedSpecialty === spec && styles.modalChipSelected,
                    ]}
                    onPress={() => setSelectedSpecialty(spec)}
                  >
                    <Text
                      style={[
                        styles.modalChipText,
                        selectedSpecialty === spec &&
                          styles.modalChipSelectedText,
                      ]}
                    >
                      {spec}
                    </Text>
                  </TouchableOpacity>
                ))}
              </View>

              <Text style={[styles.modalSectionTitle, { marginTop: 20 }]}>
                Language Spoken
              </Text>
              <View style={styles.modalChipsGrid}>
                {dynamicLanguages.map(lang => (
                  <TouchableOpacity
                    key={lang}
                    style={[
                      styles.modalChip,
                      selectedLanguage === lang && styles.modalChipSelected,
                    ]}
                    onPress={() => setSelectedLanguage(lang)}
                  >
                    <Languages
                      color={selectedLanguage === lang ? '#FFFFFF' : '#577877'}
                      size={14}
                      style={{ marginRight: 6 }}
                    />
                    <Text
                      style={[
                        styles.modalChipText,
                        selectedLanguage === lang &&
                          styles.modalChipSelectedText,
                      ]}
                    >
                      {lang}
                    </Text>
                  </TouchableOpacity>
                ))}
              </View>
            </ScrollView>

            <View style={styles.modalFooter}>
              <TouchableOpacity
                style={styles.resetButton}
                onPress={() => {
                  setSelectedSpecialty('All');
                  setSelectedLanguage('All');
                  setSearch('');
                  setFilterModal(false);
                }}
              >
                <Text style={styles.resetButtonText}>Reset All</Text>
              </TouchableOpacity>
              <TouchableOpacity
                style={styles.applyButton}
                onPress={() => setFilterModal(false)}
              >
                <Text style={styles.applyButtonText}>Apply Filters</Text>
              </TouchableOpacity>
            </View>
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
  headerRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'flex-start',
    marginBottom: 12,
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
  },
  filterIconButton: {
    width: 42,
    height: 42,
    borderRadius: 12,
    backgroundColor: '#F0F5F7',
    justifyContent: 'center',
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#E2E8F0',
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
  filterList: { paddingRight: 20, alignItems: 'center' },
  filterChip: {
    backgroundColor: '#F0F5F7',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 20,
    marginRight: 8,
  },
  selectedFilterChip: { backgroundColor: '#295255', borderColor: '#295255' },
  filterChipText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 13,
    color: '#577877',
  },
  selectedFilterChipText: { color: '#FFFFFF' },
  listContent: { padding: 20, paddingBottom: 100 },
  doctorCard: {
    backgroundColor: '#FFFFFF',
    borderRadius: 20,
    padding: 16,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: '#E2E8F0',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 1 },
    shadowOpacity: 0.03,
    shadowRadius: 3,
    elevation: 1,
  },
  doctorCardContent: { flexDirection: 'row', alignItems: 'center' },
  doctorAvatar: {
    width: 60,
    height: 60,
    borderRadius: 30,
    backgroundColor: '#EBF4F4',
    marginRight: 14,
  },
  doctorAvatarPlaceholder: {
    width: 60,
    height: 60,
    borderRadius: 30,
    backgroundColor: '#295255',
    justifyContent: 'center',
    alignItems: 'center',
    marginRight: 14,
  },
  doctorAvatarInitials: {
    fontFamily: 'Poppins-Bold',
    fontSize: 22,
    color: '#FFFFFF',
  },
  doctorDetails: { flex: 1, marginRight: 10 },
  nameRow: { flexDirection: 'row', alignItems: 'center', marginBottom: 2 },
  doctorName: { fontFamily: 'Poppins-Bold', fontSize: 16, color: '#162623' },
  doctorSpecialty: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 13,
    color: '#295255',
    marginBottom: 2,
  },
  qualificationText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 12,
    color: '#577877',
    marginBottom: 4,
  },
  metaRow: { flexDirection: 'row', alignItems: 'center', marginBottom: 4 },
  metaItem: { flexDirection: 'row', alignItems: 'center' },
  metaText: { fontFamily: 'Poppins-Medium', fontSize: 12, color: '#577877' },
  metaDot: {
    width: 3,
    height: 3,
    borderRadius: 1.5,
    backgroundColor: '#577877',
    marginHorizontal: 8,
  },
  languagesText: {
    fontFamily: 'Poppins-Regular',
    fontSize: 11,
    color: '#577877',
    marginTop: 2,
  },
  feeContainer: { alignItems: 'flex-end', justifyContent: 'center' },
  feeAmount: {
    fontFamily: 'Poppins-Bold',
    fontSize: 16,
    color: '#162623',
    marginBottom: 8,
  },
  arrowButtonBox: {
    width: 32,
    height: 32,
    borderRadius: 16,
    backgroundColor: '#EBF4F4',
    justifyContent: 'center',
    alignItems: 'center',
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
  modalOverlay: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.5)',
    justifyContent: 'flex-end',
  },
  modalContent: {
    backgroundColor: '#FFFFFF',
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    maxHeight: '80%',
    padding: 20,
  },
  modalHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 16,
  },
  modalTitle: { fontFamily: 'Poppins-Bold', fontSize: 18, color: '#162623' },
  modalScroll: { paddingBottom: 20 },
  modalSectionTitle: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#162623',
    marginBottom: 10,
  },
  modalChipsGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  modalChip: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#F0F5F7',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 14,
  },
  modalChipSelected: { backgroundColor: '#295255', borderColor: '#295255' },
  modalChipText: {
    fontFamily: 'Poppins-Medium',
    fontSize: 13,
    color: '#577877',
  },
  modalChipSelectedText: { color: '#FFFFFF' },
  modalFooter: {
    flexDirection: 'row',
    gap: 12,
    marginTop: 16,
    borderTopWidth: 1,
    borderTopColor: '#E2E8F0',
    paddingTop: 16,
  },
  resetButton: {
    flex: 1,
    backgroundColor: '#F0F5F7',
    borderRadius: 14,
    paddingVertical: 14,
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#E2E8F0',
  },
  resetButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#577877',
  },
  applyButton: {
    flex: 1,
    backgroundColor: '#295255',
    borderRadius: 14,
    paddingVertical: 14,
    alignItems: 'center',
  },
  applyButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 14,
    color: '#FFFFFF',
  },
});
