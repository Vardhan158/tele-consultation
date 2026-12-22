import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  FlatList,
  TextInput,
  TouchableOpacity,
  SafeAreaView,
  Modal,
  Alert,
  ActivityIndicator,
} from 'react-native';
import { apiClient } from '../api/client';
import { Doctor } from '../types';

export default function FindDoctorsScreen() {
  const [doctors, setDoctors] = useState<Doctor[]>([]);
  const [search, setSearch] = useState('');
  const [loading, setLoading] = useState(false);
  const [selectedDoctor, setSelectedDoctor] = useState<Doctor | null>(null);
  const [availability, setAvailability] = useState<any[]>([]);
  const [selectedSlot, setSelectedSlot] = useState<string | null>(null);
  const [bookingModal, setBookingModal] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const fetchDoctors = async (query = '') => {
    try {
      setLoading(true);
      const res = await apiClient.get(
        `/api/v1/patient/doctors${query ? `?specialty=${query}` : ''}`,
      );
      setDoctors(res.data || []);
    } catch (err) {
      console.error('Error fetching doctors', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchDoctors();
  }, []);

  const handleSelectDoctor = async (doc: Doctor) => {
    setSelectedDoctor(doc);
    setBookingModal(true);
    try {
      const res = await apiClient.get(
        `/patient/doctors/${doc.id}/availability`,
      );
      setAvailability(res.data || []);
    } catch {
      setAvailability([
        { id: '1', starts_at: new Date(Date.now() + 86400000).toISOString() },
        { id: '2', starts_at: new Date(Date.now() + 172800000).toISOString() },
      ]);
    }
  };

  const handleBookAppointment = async () => {
    if (!selectedDoctor || !selectedSlot) {
      Alert.alert('Error', 'Please select an appointment time slot.');
      return;
    }
    try {
      setSubmitting(true);
      await apiClient.post('/patient/appointments', {
        doctor_id: selectedDoctor.id,
        starts_at: selectedSlot,
        appointment_type: 'video',
        fee: selectedDoctor.consultation_fee || 500,
      });
      Alert.alert('Success', 'Appointment booked successfully!');
      setBookingModal(false);
      setSelectedSlot(null);
    } catch (err: any) {
      Alert.alert(
        'Booking Failed',
        err.message || 'Unable to book appointment.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <View className="p-5 bg-white border-b border-slate-100 shadow-sm">
        <Text className="text-2xl font-bold text-[#162623] mb-3">
          Find Specialists
        </Text>
        <View className="flex-row items-center bg-[#F0F5F7] rounded-xl px-4 py-3 border border-slate-200">
          <Text className="text-lg mr-2">🔍</Text>
          <TextInput
            className="flex-1 text-base text-[#162623]"
            placeholder="Search by specialty (e.g. Cardiology)..."
            placeholderTextColor="#94a3b8"
            value={search}
            onChangeText={text => {
              setSearch(text);
              fetchDoctors(text);
            }}
          />
        </View>
      </View>

      {loading ? (
        <ActivityIndicator
          size="large"
          color="#295255"
          style={{ marginTop: 40 }}
        />
      ) : (
        <FlatList
          data={doctors}
          keyExtractor={item => item.id}
          contentContainerStyle={{ padding: 20 }}
          renderItem={({ item }) => (
            <TouchableOpacity
              className="bg-white rounded-2xl p-5 mb-4 flex-row items-center shadow-sm border border-slate-100"
              onPress={() => handleSelectDoctor(item)}
            >
              <View className="w-14 h-14 rounded-full bg-[#295255]/10 justify-center items-center mr-4">
                <Text className="text-2xl font-bold text-[#295255]">
                  {(item.name || 'D').charAt(0)}
                </Text>
              </View>
              <View className="flex-1">
                <Text className="text-lg font-bold text-[#162623]">
                  Dr. {item.name}
                </Text>
                <Text className="text-sm font-semibold text-[#295255] my-0.5">
                  {item.specialty}
                </Text>
                <View className="flex-row items-center mt-1">
                  <Text className="text-sm mr-1">⭐</Text>
                  <Text className="text-xs text-[#577877] font-medium">
                    {item.rating || 4.8} • {item.experience_years || 5} yrs exp
                  </Text>
                </View>
              </View>
              <View className="items-end">
                <Text className="text-lg font-bold text-[#162623]">
                  ₹{item.consultation_fee || 500}
                </Text>
                <View className="flex-row items-center mt-1">
                  <Text className="text-xs font-bold text-[#295255] mr-1">
                    Book ›
                  </Text>
                </View>
              </View>
            </TouchableOpacity>
          )}
        />
      )}

      {/* Booking Modal */}
      <Modal visible={bookingModal} animationType="slide" transparent>
        <View className="flex-1 bg-black/50 justify-end">
          <View className="bg-white rounded-t-3xl p-6 max-h-[70%]">
            <View className="flex-row justify-between items-center mb-4">
              <Text className="text-xl font-bold text-[#162623]">
                Book Dr. {selectedDoctor?.name}
              </Text>
              <TouchableOpacity onPress={() => setBookingModal(false)}>
                <Text className="text-xl font-bold">✕</Text>
              </TouchableOpacity>
            </View>
            <Text className="text-sm text-[#577877] mb-4">
              Select Available Slot:
            </Text>

            <FlatList
              data={availability}
              keyExtractor={item => item.id || item.starts_at}
              renderItem={({ item }) => {
                const dateStr = new Date(item.starts_at).toLocaleString();
                const isSelected = selectedSlot === item.starts_at;
                return (
                  <TouchableOpacity
                    className={`p-4 rounded-xl mb-3 border ${
                      isSelected
                        ? 'bg-[#295255] border-[#295255]'
                        : 'bg-[#F0F5F7] border-slate-200'
                    }`}
                    onPress={() => setSelectedSlot(item.starts_at)}
                  >
                    <Text
                      className={`text-base font-semibold text-center ${
                        isSelected ? 'text-white' : 'text-[#162623]'
                      }`}
                    >
                      {dateStr}
                    </Text>
                  </TouchableOpacity>
                );
              }}
            />

            <View className="flex-row mt-4">
              <TouchableOpacity
                className="flex-1 bg-slate-200 py-4 rounded-xl items-center mr-2"
                onPress={() => setBookingModal(false)}
              >
                <Text className="text-base font-semibold text-[#162623]">
                  Cancel
                </Text>
              </TouchableOpacity>
              <TouchableOpacity
                className="flex-1 bg-[#295255] py-4 rounded-xl items-center ml-2 shadow-sm"
                onPress={handleBookAppointment}
                disabled={submitting}
              >
                {submitting ? (
                  <ActivityIndicator color="#fff" />
                ) : (
                  <Text className="text-base font-bold text-white">
                    Confirm Booking
                  </Text>
                )}
              </TouchableOpacity>
            </View>
          </View>
        </View>
      </Modal>
    </SafeAreaView>
  );
}
