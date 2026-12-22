import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  FlatList,
  SafeAreaView,
  ActivityIndicator,
  RefreshControl,
} from 'react-native';
import { apiClient } from '../../../api/client';

export default function NotificationsScreen() {
  const [notifications, setNotifications] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const fetchNotifications = async () => {
    try {
      setLoading(true);
      const res = await apiClient
        .get('/patient/notifications')
        .catch(() => ({ data: [] }));
      setNotifications(res.data || []);
    } catch {
      setNotifications([]);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchNotifications();
  }, []);

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <View className="p-5 bg-white border-b border-slate-100 shadow-sm">
        <Text className="text-2xl font-bold text-[#162623]">Notifications</Text>
      </View>

      {loading && !refreshing ? (
        <ActivityIndicator
          size="large"
          color="#295255"
          style={{ marginTop: 40 }}
        />
      ) : (
        <FlatList
          data={notifications}
          keyExtractor={(item, index) => item.id || String(index)}
          contentContainerStyle={{ padding: 20 }}
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={() => {
                setRefreshing(true);
                fetchNotifications();
              }}
            />
          }
          ListEmptyComponent={
            <View className="items-center mt-20">
              <Text className="text-4xl mb-2">🔔</Text>
              <Text className="text-base text-[#577877] font-medium">
                No new notifications.
              </Text>
            </View>
          }
          renderItem={({ item }) => (
            <View className="bg-white rounded-2xl p-4 mb-3 shadow-sm border border-slate-100">
              <Text className="text-base font-bold text-[#162623] mb-1">
                {item.title || 'Notification'}
              </Text>
              <Text className="text-sm text-[#577877] mb-2">
                {item.message || item.body}
              </Text>
              <Text className="text-xs text-slate-400">
                {new Date(item.created_at || Date.now()).toLocaleString()}
              </Text>
            </View>
          )}
        />
      )}
    </SafeAreaView>
  );
}
