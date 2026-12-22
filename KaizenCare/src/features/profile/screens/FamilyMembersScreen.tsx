import React, { useEffect, useState, useCallback } from 'react';
import {
  View,
  Text,
  ScrollView,
  TextInput,
  TouchableOpacity,
  StyleSheet,
  ActivityIndicator,
  Alert,
  RefreshControl,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  ArrowLeft,
  Users,
  UserPlus,
  AlertCircle,
  RefreshCw,
} from 'lucide-react-native';
import { apiClient } from '../../../api/client';
import { FamilyMember } from '../../../types';

export default function FamilyMembersScreen({ navigation }: any) {
  const [familyMembers, setFamilyMembers] = useState<FamilyMember[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [newMemberName, setNewMemberName] = useState('');
  const [newMemberRelation, setNewMemberRelation] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const fetchFamily = useCallback(async (isRefresh = false) => {
    try {
      if (isRefresh) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError(null);
      const res = await apiClient.get('/patient/family-members');
      setFamilyMembers(res.data || []);
    } catch (err: any) {
      setError(err?.message || 'Failed to load family members.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    fetchFamily();
  }, [fetchFamily]);

  const handleAddFamilyMember = async () => {
    if (!newMemberName.trim() || !newMemberRelation.trim()) {
      Alert.alert('Error', 'Please enter both name and relation.');
      return;
    }
    try {
      setSubmitting(true);
      await apiClient.post('/patient/family-members', {
        name: newMemberName.trim(),
        relation: newMemberRelation.trim(),
        age: 30,
        gender: 'Other',
      });
      setNewMemberName('');
      setNewMemberRelation('');
      await fetchFamily(true);
      Alert.alert('Success', 'Family member added successfully.');
    } catch (err: any) {
      Alert.alert('Error', err.message || 'Failed to add family member.');
    } finally {
      setSubmitting(false);
    }
  };

  if (loading && !refreshing) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <ActivityIndicator size="large" color="#295255" />
        <Text style={styles.loadingText}>Loading family members...</Text>
      </SafeAreaView>
    );
  }

  if (error && !familyMembers.length) {
    return (
      <SafeAreaView style={styles.centerContainer}>
        <AlertCircle color="#D92D20" size={48} />
        <Text style={styles.errorTitle}>Unable to load data</Text>
        <Text style={styles.errorText}>{error}</Text>
        <TouchableOpacity
          style={styles.retryButton}
          onPress={() => fetchFamily()}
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
      <View style={styles.headerRow}>
        <TouchableOpacity
          style={styles.backButton}
          onPress={() => navigation.goBack()}
          accessibilityLabel="Go back"
          accessibilityRole="button"
        >
          <ArrowLeft color="#162623" size={22} />
        </TouchableOpacity>
        <Text style={styles.headerTitle}>Family Members</Text>
        <View style={{ width: 40 }} />
      </View>

      <ScrollView
        contentContainerStyle={styles.scrollContent}
        showsVerticalScrollIndicator={false}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => fetchFamily(true)}
            tintColor="#295255"
          />
        }
      >
        {/* List Card */}
        <View style={styles.card}>
          <Text style={styles.cardTitle}>Registered Dependents</Text>
          {familyMembers.length > 0 ? (
            familyMembers.map(m => (
              <View key={m.id} style={styles.memberItem}>
                <View style={styles.memberAvatarBox}>
                  <Users color="#295255" size={20} />
                </View>
                <View style={{ flex: 1 }}>
                  <Text style={styles.memberName}>{m.name}</Text>
                  <Text style={styles.memberRelation}>{m.relation}</Text>
                </View>
              </View>
            ))
          ) : (
            <View style={styles.emptyContainer}>
              <Users color="#94A3B8" size={40} style={{ marginBottom: 8 }} />
              <Text style={styles.emptyTitle}>No family members added</Text>
              <Text style={styles.emptySubtitle}>
                Add family members or dependents to manage their care in one
                place.
              </Text>
            </View>
          )}
        </View>

        {/* Add Member Card */}
        <View style={styles.card}>
          <Text style={styles.cardTitle}>Add New Family Member</Text>

          <Text style={styles.inputLabel}>Full Name</Text>
          <TextInput
            style={styles.input}
            placeholder="e.g. Jane Doe"
            placeholderTextColor="#577877"
            value={newMemberName}
            onChangeText={setNewMemberName}
          />

          <Text style={styles.inputLabel}>Relation</Text>
          <TextInput
            style={styles.input}
            placeholder="e.g. Spouse, Parent, Child"
            placeholderTextColor="#577877"
            value={newMemberRelation}
            onChangeText={setNewMemberRelation}
          />

          <TouchableOpacity
            style={[styles.addButton, submitting && { opacity: 0.7 }]}
            onPress={handleAddFamilyMember}
            disabled={submitting}
          >
            {submitting ? (
              <ActivityIndicator color="#FFFFFF" />
            ) : (
              <>
                <UserPlus
                  color="#FFFFFF"
                  size={18}
                  style={{ marginRight: 8 }}
                />
                <Text style={styles.addButtonText}>Add Family Member</Text>
              </>
            )}
          </TouchableOpacity>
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
  card: {
    backgroundColor: '#FFFFFF',
    borderRadius: 20,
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
  cardTitle: {
    fontFamily: 'Poppins-Bold',
    fontSize: 17,
    color: '#162623',
    marginBottom: 16,
  },
  memberItem: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#F0F5F7',
  },
  memberAvatarBox: {
    width: 44,
    height: 44,
    borderRadius: 14,
    backgroundColor: '#EBF4F4',
    justifyContent: 'center',
    alignItems: 'center',
    marginRight: 12,
  },
  memberName: { fontFamily: 'Poppins-Bold', fontSize: 15, color: '#162623' },
  memberRelation: {
    fontFamily: 'Poppins-Regular',
    fontSize: 13,
    color: '#577877',
  },
  emptyContainer: { alignItems: 'center', paddingVertical: 24 },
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
  },
  inputLabel: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 13,
    color: '#162623',
    marginBottom: 6,
  },
  input: {
    backgroundColor: '#F0F5F7',
    borderWidth: 1,
    borderColor: '#E2E8F0',
    borderRadius: 14,
    paddingHorizontal: 14,
    paddingVertical: 12,
    fontFamily: 'Poppins-Regular',
    fontSize: 14,
    color: '#162623',
    marginBottom: 16,
  },
  addButton: {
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
  addButtonText: {
    fontFamily: 'Poppins-SemiBold',
    fontSize: 15,
    color: '#FFFFFF',
  },
});
