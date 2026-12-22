import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  ScrollView,
  TextInput,
  TouchableOpacity,
  RefreshControl,
  SafeAreaView,
} from 'react-native';
import { apiClient } from '../api/client';
import { Appointment } from '../types';

export default function DashboardScreen({ navigation }: any) {
  const [appointments, setAppointments] = useState<Appointment[]>([]);
  const [refreshing, setRefreshing] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');

  const fetchData = async () => {
    try {
      setRefreshing(true);
      const apptRes = await apiClient.get('/patient/appointments');
      setAppointments(apptRes.data || []);
    } catch (err) {
      console.error('Error fetching dashboard data', err);
    } finally {
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchData();
  }, []);

  const upcomingAppt = appointments.find(
    a => a.status === 'scheduled' || a.status === 'in_progress',
  );

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <ScrollView
        contentContainerStyle={{ padding: 20 }}
        refreshControl={
          <RefreshControl refreshing={refreshing} onRefresh={fetchData} />
        }
      >
        {/* Header */}
        <View className="flex-row justify-between items-center mb-6">
          <View>
            <Text className="text-sm text-[#577877] font-medium">
              Welcome to
            </Text>
            <Text className="text-2xl font-bold text-[#162623]">
              Kaizen Care
            </Text>
          </View>
          <TouchableOpacity
            className="w-11 h-11 rounded-full bg-white justify-center items-center shadow-sm border border-slate-100"
            onPress={() => navigation.navigate('Notifications')}
          >
            <Text className="text-xl">🔔</Text>
          </TouchableOpacity>
        </View>

        {/* Search & Find Doctor Card Banner */}
        <View className="bg-white rounded-3xl p-5 mb-6 shadow-sm border border-slate-100">
          <Text className="text-lg font-bold text-[#162623] mb-3">
            How can we help you?
          </Text>
          <View className="flex-row items-center bg-[#F0F5F7] rounded-xl px-4 py-3 mb-4 border border-slate-200">
            <Text className="text-base mr-2">🔍</Text>
            <TextInput
              className="flex-1 text-base text-[#162623]"
              placeholder="Search doctors or specialties"
              placeholderTextColor="#94a3b8"
              value={searchQuery}
              onChangeText={setSearchQuery}
              onSubmitEditing={() => navigation.navigate('FindDoctors')}
            />
          </View>
          <TouchableOpacity
            className="bg-[#295255] rounded-2xl py-4 items-center shadow-sm"
            onPress={() => navigation.navigate('FindDoctors')}
          >
            <Text className="text-white font-bold text-lg">Find a Doctor</Text>
          </TouchableOpacity>
        </View>

        {/* Quick Actions */}
        <View className="mb-6">
          <Text className="text-lg font-bold text-[#162623] mb-3">
            Quick actions
          </Text>
          <View className="flex-row flex-wrap justify-between">
            <TouchableOpacity
              className="w-[48%] bg-white rounded-2xl p-4 mb-4 shadow-sm border border-slate-100 flex-row items-center"
              onPress={() => navigation.navigate('Appointments')}
            >
              <Text className="text-2xl mr-3">📅</Text>
              <Text className="text-base font-bold text-[#162623]">
                Appointments
              </Text>
            </TouchableOpacity>

            <TouchableOpacity
              className="w-[48%] bg-white rounded-2xl p-4 mb-4 shadow-sm border border-slate-100 flex-row items-center"
              onPress={() => navigation.navigate('Prescriptions')}
            >
              <Text className="text-2xl mr-3">💊</Text>
              <Text className="text-base font-bold text-[#162623]">
                Prescriptions
              </Text>
            </TouchableOpacity>

            <TouchableOpacity
              className="w-[48%] bg-white rounded-2xl p-4 mb-4 shadow-sm border border-slate-100 flex-row items-center"
              onPress={() => navigation.navigate('Profile')}
            >
              <Text className="text-2xl mr-3">👥</Text>
              <Text className="text-base font-bold text-[#162623]">
                Family Members
              </Text>
            </TouchableOpacity>

            <TouchableOpacity
              className="w-[48%] bg-white rounded-2xl p-4 mb-4 shadow-sm border border-slate-100 flex-row items-center"
              onPress={() => navigation.navigate('Insurance')}
            >
              <Text className="text-2xl mr-3">🛡️</Text>
              <Text className="text-base font-bold text-[#162623]">
                Insurance
              </Text>
            </TouchableOpacity>
          </View>
        </View>

        {/* Upcoming appointments */}
        <View className="mb-6">
          <Text className="text-lg font-bold text-[#162623] mb-3">
            Upcoming appointments
          </Text>
          {upcomingAppt ? (
            <View className="bg-white rounded-2xl p-5 shadow-sm border border-slate-100">
              <View className="flex-row justify-between items-center mb-2">
                <Text className="text-lg font-bold text-[#295255]">
                  Dr. {upcomingAppt.doctor_name || 'Specialist'}
                </Text>
                <View className="bg-[#295255]/10 px-3 py-1 rounded-full">
                  <Text className="text-[#295255] text-xs font-semibold uppercase">
                    {upcomingAppt.status}
                  </Text>
                </View>
              </View>
              <Text className="text-sm text-[#577877] mb-4">
                📅 {new Date(upcomingAppt.starts_at).toLocaleString()}
              </Text>
              <TouchableOpacity
                className="bg-[#295255] rounded-xl py-3.5 flex-row justify-center items-center shadow-sm"
                onPress={() =>
                  navigation.navigate('VideoConsultation', {
                    appointmentId: upcomingAppt.id,
                  })
                }
              >
                <Text className="text-lg mr-2">📹</Text>
                <Text className="text-white font-bold text-base">
                  Join Consultation
                </Text>
              </TouchableOpacity>
            </View>
          ) : (
            <View className="bg-white rounded-2xl p-6 shadow-sm border border-slate-100 items-center">
              <Text className="text-3xl mb-2">📅</Text>
              <Text className="text-sm text-[#577877] font-medium text-center">
                Appointment content loaded from API
              </Text>
            </View>
          )}
        </View>
      </ScrollView>
    </SafeAreaView>
  );
}
