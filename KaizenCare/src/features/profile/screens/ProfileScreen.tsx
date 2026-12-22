import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  SafeAreaView,
  ScrollView,
  Alert,
  ActivityIndicator,
} from 'react-native';
import { useAuthStore } from '../../../store/authStore';
import { apiClient } from '../../../api/client';
import { FamilyMember } from '../../../types';

export default function ProfileScreen() {
  const user = useAuthStore(state => state.user);
  const logout = useAuthStore(state => state.logout);
  const updateProfile = useAuthStore(state => state.updateProfile);

  const [fullName, setFullName] = useState(user?.full_name || '');
  const [phone, setPhone] = useState(user?.phone || '');
  const [gender, setGender] = useState(user?.gender || '');
  const [bloodGroup, setBloodGroup] = useState(user?.blood_group || '');
  const [familyMembers, setFamilyMembers] = useState<FamilyMember[]>([]);
  const [newMemberName, setNewMemberName] = useState('');
  const [newMemberRelation, setNewMemberRelation] = useState('');
  const [loading, setLoading] = useState(false);

  const fetchFamily = async () => {
    try {
      const res = await apiClient.get('/patient/family-members');
      setFamilyMembers(res.data || []);
    } catch {
      setFamilyMembers([]);
    }
  };

  useEffect(() => {
    fetchFamily();
  }, []);

  const handleUpdateProfile = async () => {
    try {
      setLoading(true);
      await apiClient.patch('/patient/profile', {
        full_name: fullName,
        phone,
        gender,
        blood_group: bloodGroup,
      });
      updateProfile({
        full_name: fullName,
        phone,
        gender,
        blood_group: bloodGroup,
      });
      Alert.alert('Success', 'Profile updated successfully.');
    } catch (err: any) {
      Alert.alert('Error', err.message || 'Failed to update profile.');
    } finally {
      setLoading(false);
    }
  };

  const handleAddFamilyMember = async () => {
    if (!newMemberName || !newMemberRelation) {
      Alert.alert('Error', 'Please enter name and relation.');
      return;
    }
    try {
      await apiClient.post('/patient/family-members', {
        name: newMemberName,
        relation: newMemberRelation,
        age: 30,
        gender: 'Other',
      });
      setNewMemberName('');
      setNewMemberRelation('');
      fetchFamily();
      Alert.alert('Success', 'Family member added.');
    } catch (err: any) {
      Alert.alert('Error', err.message || 'Failed to add family member.');
    }
  };

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <ScrollView contentContainerStyle={{ padding: 20 }}>
        <View className="items-center mb-6">
          <View className="w-20 h-20 rounded-full bg-[#295255] justify-center items-center mb-3 shadow-sm">
            <Text className="text-white text-3xl font-bold">
              {(user?.full_name || 'P').charAt(0).toUpperCase()}
            </Text>
          </View>
          <Text className="text-2xl font-bold text-[#162623]">
            {user?.full_name}
          </Text>
          <Text className="text-sm text-[#577877] mt-0.5">{user?.email}</Text>
        </View>

        {/* Profile Card */}
        <View className="bg-white rounded-2xl p-6 mb-6 shadow-sm border border-slate-100">
          <Text className="text-lg font-bold text-[#162623] mb-4">
            Personal Information
          </Text>
          <Text className="text-sm font-semibold text-[#162623] mb-2">
            Full Name
          </Text>
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
            value={fullName}
            onChangeText={setFullName}
          />
          <Text className="text-sm font-semibold text-[#162623] mb-2">
            Phone Number
          </Text>
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
            value={phone}
            onChangeText={setPhone}
            keyboardType="phone-pad"
          />
          <Text className="text-sm font-semibold text-[#162623] mb-2">
            Gender
          </Text>
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
            value={gender}
            onChangeText={setGender}
          />
          <Text className="text-sm font-semibold text-[#162623] mb-2">
            Blood Group
          </Text>
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-6"
            value={bloodGroup}
            onChangeText={setBloodGroup}
          />

          <TouchableOpacity
            className="bg-[#295255] rounded-xl py-4 items-center shadow-sm"
            onPress={handleUpdateProfile}
            disabled={loading}
          >
            {loading ? (
              <ActivityIndicator color="#fff" />
            ) : (
              <Text className="text-white font-bold text-lg">Save Changes</Text>
            )}
          </TouchableOpacity>
        </View>

        {/* Family Members Card */}
        <View className="bg-white rounded-2xl p-6 mb-6 shadow-sm border border-slate-100">
          <Text className="text-lg font-bold text-[#162623] mb-4">
            Family Members
          </Text>
          {familyMembers.map(m => (
            <View key={m.id} className="py-3 border-b border-slate-100">
              <Text className="text-base font-semibold text-[#162623]">
                {m.name} ({m.relation})
              </Text>
            </View>
          ))}

          <Text className="text-sm font-semibold text-[#162623] mt-5 mb-2">
            Add Family Member
          </Text>
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-3"
            placeholder="Name"
            placeholderTextColor="#94a3b8"
            value={newMemberName}
            onChangeText={setNewMemberName}
          />
          <TextInput
            className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
            placeholder="Relation (e.g. Spouse, Parent)"
            placeholderTextColor="#94a3b8"
            value={newMemberRelation}
            onChangeText={setNewMemberRelation}
          />
          <TouchableOpacity
            className="bg-[#295255]/10 rounded-xl py-3.5 flex-row justify-center items-center"
            onPress={handleAddFamilyMember}
          >
            <Text className="text-[#295255] font-bold text-base">
              ➕ Add Member
            </Text>
          </TouchableOpacity>
        </View>

        {/* Logout Button */}
        <TouchableOpacity
          className="bg-red-50 border border-red-200 rounded-2xl py-4 flex-row justify-center items-center mb-8 shadow-sm"
          onPress={logout}
        >
          <Text className="text-red-700 font-bold text-lg">🚪 Sign Out</Text>
        </TouchableOpacity>
      </ScrollView>
    </SafeAreaView>
  );
}
