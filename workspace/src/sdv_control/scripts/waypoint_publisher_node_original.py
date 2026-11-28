#!/usr/bin/env python3
"""
Nodo que publica waypoints desde archivo YAML al Stanley Controller
Publica continuamente el waypoint objetivo basado en lookahead
"""

import rclpy
from rclpy.node import Node
from visualization_msgs.msg import Marker
from geometry_msgs.msg import Point
from tf2_ros import TransformException
from tf2_ros.buffer import Buffer
from tf2_ros.transform_listener import TransformListener
import yaml
import math

# CONFIGURACIÓN - COPIA/PEGA TU DIRECTORIO AQUÍ
# ============================================================================
WAYPOINTS_YAML = "/home/vanttec/vanttec_sdv/workspace/src/sdv_control/config/rutas/waypoints_path_HUB_2.yaml"
# ============================================================================


class WaypointPublisher(Node):
    def __init__(self):
        super().__init__('waypoint_publisher')
        
        #naturalmente en 4
        self.declare_parameter('waypoints_file', WAYPOINTS_YAML)
        self.declare_parameter('lookahead_distance', 3.2)
        self.declare_parameter('waypoint_reached_distance', 1.0)
        self.declare_parameter('publish_rate', 10.0)
        
        waypoints_file = self.get_parameter('waypoints_file').value
        self.lookahead_distance = self.get_parameter('lookahead_distance').value
        self.waypoint_reached_distance = self.get_parameter('waypoint_reached_distance').value
        publish_rate = self.get_parameter('publish_rate').value
        
        # Usar la variable configurada al inicio si no se especifica parámetro
        if not waypoints_file:
            waypoints_file = WAYPOINTS_YAML
        
        self.waypoints = self.load_waypoints(waypoints_file)
        self.current_idx = 0
        self.path_initialized = False
        
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)
        
        self.publisher = self.create_publisher(Marker, '/target_waypoint_marker', 10)
        
        timer_period = 1.0 / publish_rate
        self.timer = self.create_timer(timer_period, self.timer_callback)
        
        self.get_logger().info(f'Waypoint publisher iniciado')
        self.get_logger().info(f'Archivo: {waypoints_file}')
        self.get_logger().info(f'Waypoints cargados: {len(self.waypoints)}')
        self.get_logger().info(f'Lookahead distance: {self.lookahead_distance}m')
        self.get_logger().info(f'Waypoint reach distance: {self.waypoint_reached_distance}m')
    
    def load_waypoints(self, filepath):
        """Carga waypoints desde YAML"""
        with open(filepath, 'r') as f:
            data = yaml.safe_load(f)
        
        waypoints = []
        for wp in data['waypoints']:
            waypoints.append([wp['x'], wp['y'], wp['z']])
        
        self.get_logger().info(f'Cargados {len(waypoints)} waypoints desde {filepath}')
        return waypoints
    
    def get_vehicle_position(self):
        """Obtiene posición del vehículo en frame map"""
        try:
            transform = self.tf_buffer.lookup_transform(
                'map', 'velodyne',
                rclpy.time.Time())
            
            x = transform.transform.translation.x
            y = transform.transform.translation.y
            z = transform.transform.translation.z -1.45 #Removi el -1.5 inecesario
            
            return (x, y, z)
        except TransformException as ex:
            self.get_logger().warn(f'Transform error: {ex}', throttle_duration_sec=2.0)
            return None
    
    def distance_2d(self, p1, p2):
        """Distancia euclidiana 2D"""
        return math.sqrt((p1[0] - p2[0])**2 + (p1[1] - p2[1])**2)

    def closest_waypoint_index(self, vehicle_pos):
        """Encuentra el waypoint más cercano, priorizando el inicio en recorridos cerrados (loops)"""
        min_dist = float('inf')
        closest_idx = 0

        for i in range(len(self.waypoints)):
            dist = self.distance_2d(vehicle_pos, self.waypoints[i])
            if dist < min_dist:
                min_dist = dist
                closest_idx = i
            # Si nos empezamos a alejar significativamente del mínimo local encontrado, 
            # detenemos la búsqueda (evita que tome puntos del final del loop)
            elif dist > min_dist + 3.0 and min_dist < 5.0:
                break

        return closest_idx, min_dist

    def update_progress_index(self, vehicle_pos):
        """Avanza el índice de progreso sin permitir que retroceda"""
        if not self.path_initialized:
            self.current_idx, _ = self.closest_waypoint_index(vehicle_pos)
            self.path_initialized = True

        while self.current_idx < len(self.waypoints) - 1:
            current_wp = self.waypoints[self.current_idx]
            if self.distance_2d(vehicle_pos, current_wp) > self.waypoint_reached_distance:
                break
            self.current_idx += 1
    
    def find_target_waypoint(self, vehicle_pos):
        """Encuentra waypoint objetivo avanzando siempre hacia adelante"""

        self.update_progress_index(vehicle_pos)

        min_dist = self.distance_2d(vehicle_pos, self.waypoints[self.current_idx])
        target_idx = self.current_idx

        for i in range(self.current_idx, len(self.waypoints)):
            dist = self.distance_2d(vehicle_pos, self.waypoints[i])
            if dist >= self.lookahead_distance:
                target_idx = i
                break

        if target_idx >= len(self.waypoints):
            target_idx = len(self.waypoints) - 1

        return target_idx, min_dist
    
    def timer_callback(self):
        """Publica waypoint objetivo continuamente"""
        vehicle_pos = self.get_vehicle_position()
        
        if vehicle_pos is None:
            return
        
        target_idx, min_dist = self.find_target_waypoint(vehicle_pos)
        target_wp = self.waypoints[target_idx]
        
        # Crear mensaje Marker
        marker = Marker()
        marker.header.frame_id = 'map'
        marker.header.stamp = self.get_clock().now().to_msg()
        marker.type = Marker.POINTS
        marker.action = Marker.ADD
        
        pt = Point()
        pt.x = target_wp[0]
        pt.y = target_wp[1]
        pt.z = target_wp[2]
        marker.points.append(pt)
        
        marker.scale.x = 0.2
        marker.scale.y = 0.2
        marker.color.r = 1.0
        marker.color.g = 0.0
        marker.color.b = 0.0
        marker.color.a = 1.0
        
        self.publisher.publish(marker)
        
        progress = 100.0 * self.current_idx / max(len(self.waypoints) - 1, 1)
        self.get_logger().info(
            f'Progreso: {progress:.1f}% ({self.current_idx}/{len(self.waypoints)}) | '
            f'Distancia al path: {min_dist:.2f}m',
            throttle_duration_sec=1.0)
        
        if self.current_idx >= len(self.waypoints) - 1:
            self.get_logger().info('Path completado!', throttle_duration_sec=2.0)


def main(args=None):
    rclpy.init(args=args)
    node = WaypointPublisher()
    
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
