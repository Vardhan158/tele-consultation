import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  FlatList,
  TouchableOpacity,
  SafeAreaView,
  Alert,
  ActivityIndicator,
  RefreshControl,
} from 'react-native';
import { apiClient } from '../api/client';
import { Appointment } from '../types';

export default function AppointmentsScreen({ navigation }: any) {
  const [appointments, setAppointments] = useState<Appointment[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const fetchAppointments = async () => {
    try {
      setLoading(true);
      const res = await apiClient.get('/patient/appointments');
      setAppointments(res.data || []);
    } catch (err) {
      console.error('Error fetching appointments', err);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchAppointments();
  }, []);

  const handleCancel = async (id: string) => {
    Alert.alert(
      'Cancel Appointment',
      'Are you sure you want to cancel this appointment?',
      [
        { text: 'No', style: 'cancel' },
        {
          text: 'Yes, Cancel',
          style: 'destructive',
          onPress: async () => {
            try {
              await apiClient.post(`/patient/appointments/${id}/cancel`, {
                reason: 'Patient requested cancellation',
              });
              Alert.alert('Success', 'Appointment cancelled.');
              fetchAppointments();
            } catch (err: any) {
              Alert.alert(
                'Error',
                err.message || 'Unable to cancel appointment.',
              );
            }
          },
        },
      ],
    );
  };

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <View className="p-5 bg-white border-b border-slate-100 shadow-sm">
        <Text className="text-2xl font-bold text-[#162623]">
          My Appointments
        </Text>
      </View>

      {loading && !refreshing ? (
        <ActivityIndicator
          size="large"
          color="#295255"
          style={{ marginTop: 40 }}
        />
      ) : (
        <FlatList
          data={appointments}
          keyExtractor={item => item.id}
          contentContainerStyle={{ padding: 20 }}
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={() => {
                setRefreshing(true);
                fetchAppointments();
              }}
            />
          }
          ListEmptyComponent={
            <View className="items-center mt-20">
              <Text className="text-4xl mb-2">📅</Text>
              <Text className="text-base text-[#577877] font-medium">
                No appointments found.
              </Text>
            </View>
          }
          renderItem={({ item }) => (
            <View className="bg-white rounded-2xl p-5 mb-4 shadow-sm border border-slate-100">
              <View className="flex-row justify-between items-center mb-2">
                <Text className="text-lg font-bold text-[#162623]">
                  Dr. {item.doctor_name || 'Specialist'}
                </Text>
                <View
                  className={`px-3 py-1 rounded-full ${
                    item.status === 'completed'
                      ? 'bg-emerald-100'
                      : item.status === 'cancelled'
                      ? 'bg-red-100'
                      : 'bg-[#295255]/10'
                  }`}
                >
                  <Text
                    className={`text-xs font-bold uppercase ${
                      item.status === 'completed'
                        ? 'text-emerald-800'
                        : item.status === 'cancelled'
                        ? 'text-red-800'
                        : 'text-[#295255]'
                    }`}
                  >
                    {item.status}
                  </Text>
                </View>
              </View>
              <Text className="text-sm text-[#577877] mb-2 font-medium">
                📅 {new Date(item.starts_at).toLocaleString()}
              </Text>
              <Text className="text-sm text-[#577877] mb-4">
                Fee: ₹{item.fee}
              </Text>

              <View className="flex-row justify-end space-x-3">
                {(item.status === 'scheduled' ||
                  item.status === 'in_progress') && (
                  <>
                    <TouchableOpacity
                      className="bg-[#295255] px-4 py-2.5 rounded-xl flex-row items-center mr-2 shadow-sm"
                      onPress={() =>
                        navigation.navigate('VideoConsultation', {
                          appointmentId: item.id,
                        })
                      }
                    >
                      <Text className="text-white font-bold text-sm">
                        📹 Join Video
                      </Text>
                    </TouchableOpacity>
                    <TouchableOpacity
                      className="bg-red-50 border border-red-200 px-4 py-2.5 rounded-xl flex-row items-center"
                      onPress={() => handleCancel(item.id)}
                    >
                      <Text className="text-red-700 font-bold text-sm">
                        ✕ Cancel
                      </Text>
                    </TouchableOpacity>
                  </>
                )}
              </View>
            </View>
          )}
        />
      )}
    </SafeAreaView>
  );
}
